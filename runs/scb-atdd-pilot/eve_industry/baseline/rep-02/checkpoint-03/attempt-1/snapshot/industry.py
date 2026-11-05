#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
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
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return int(Decimal(v))
        except (TypeError, ValueError, InvalidOperation):
            return default


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    if not os.path.exists(path):
        return {}
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        pass
    result = {}
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            key = key.strip().strip("'\"")
            val = val.strip().strip("'\"")
            if key and val:
                result[key] = val
    return result


def format_volume(value):
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    text = format(d, "f")
    if "." not in text:
        text += ".00"
    intpart, frac = text.split(".")
    frac = frac.rstrip("0")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{intpart}.{frac}"


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_ids = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(r["typeID"])
            if tid is None:
                continue
            r["_id"] = tid
            r["_published"] = to_int(r.get("published"), 0) == 1
            self.types[tid] = r
            self.name_to_ids.setdefault(r["typeName"], []).append(tid)
        self.groups = {to_int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {to_int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")}
        self.market_groups = {
            to_int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_groups = {
            to_int(r["metaGroupID"]): r["metaGroupName"] for r in read_csv(path, "invMetaGroups.csv.bz2")
        }
        self.meta_types = {
            to_int(r["typeID"]): to_int(r["metaGroupID"]) for r in read_csv(path, "invMetaTypes.csv.bz2")
        }
        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(to_int(r["typeID"]), to_int(r["activityID"]))] = to_int(r["time"], 0)
        # blueprint -> activity -> list of (product, qty)
        self.bp_products = {}
        # product -> list of (blueprint, activity)
        self.product_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            bp, act = to_int(r["typeID"]), to_int(r["activityID"])
            prod, qty = to_int(r["productTypeID"]), to_int(r["quantity"], 0)
            if act not in BUILD_ACTIVITIES:
                continue
            self.bp_products.setdefault(bp, {}).setdefault(act, []).append((prod, qty))
            self.product_sources.setdefault(prod, []).append((bp, act))
        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            bp, act = to_int(r["typeID"]), to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (bp, act)
            mats = self.materials.setdefault(key, {})
            mid = to_int(r["materialTypeID"])
            mats[mid] = mats.get(mid, 0) + to_int(r["quantity"], 0)
        self.ship_volumes = load_ship_volumes(path)

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["_published"])

    def find_type(self, name):
        ids = self.name_to_ids.get(name, [])
        pub = [i for i in ids if self.types[i]["_published"]]
        return sorted(pub)[0] if pub else None

    def sources_for(self, product):
        srcs = [
            (bp, act)
            for bp, act in self.product_sources.get(product, [])
            if self.is_published(bp)
        ]
        srcs.sort(key=lambda s: (0 if s[1] == MANUFACTURING else 1, s[0]))
        return srcs

    def is_buildable(self, tid):
        return bool(self.sources_for(tid))

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity_id) or None."""
        tid = self.find_type(name)
        if tid is None:
            return None
        if tid in self.bp_products:
            acts = self.bp_products[tid]
            act = MANUFACTURING if MANUFACTURING in acts else sorted(acts)[0]
            prod = acts[act][0][0]
            return prod, tid, act
        srcs = self.sources_for(tid)
        if not srcs:
            return None
        bp, act = srcs[0]
        return tid, bp, act

    def category_group(self, tid):
        t = self.types[tid]
        g = self.groups.get(to_int(t["groupID"]), {})
        c = self.categories.get(to_int(g.get("categoryID")), {})
        return c.get("categoryName", "Unknown"), g.get("groupName", "Unknown")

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
        name = self.meta_groups.get(self.meta_types.get(tid), "") or ""
        if "Tech III" in name:
            return "Tech III"
        if "Tech II" in name:
            return "Tech II"
        return "Tech I"

    def volume(self, tid):
        t = self.types[tid]
        cat, grp = self.category_group(tid)
        if cat == "Ship" and grp in self.ship_volumes:
            return format_volume(self.ship_volumes[grp])
        return format_volume(t.get("volume", "0"))


def render_table(rows, headers=("Item", "Quantity", "Buildable")):
    headers = list(headers)
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)) + " |"]
    lines.append("|" + "|".join(":" + "-" * widths[i] + ":" for i in range(len(headers))) + "|")
    for row in rows:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(row)) + " |")
    return lines


def cmd_recipe(args):
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"Error: no buildable item or blueprint named '{args.name}'", file=sys.stderr)
        return 1
    prod, bp, act = resolved
    if prod not in sde.types:
        print(f"Error: product type {prod} not found", file=sys.stderr)
        return 1
    out_qty = 0
    for p, q in sde.bp_products.get(bp, {}).get(act, []):
        if p == prod:
            out_qty = q
            break
    seconds = sde.activity_time.get((bp, act), 0)
    te = getattr(args, "time_efficiency", 0) or 0
    me = getattr(args, "material_efficiency", 0) or 0
    show_waste = bool(getattr(args, "display_waste", False))
    runs = 1
    # Exact integer arithmetic: ceil(seconds * (1 - TE/100) / 60)
    minutes = -(-(seconds * (100 - te)) // 6000)
    cat, grp = sde.category_group(prod)

    def needed(qty, eff):
        if act != MANUFACTURING:
            return qty * runs
        # ceil(max(1, qty * (1 - ME/100) * runs)) with exact arithmetic
        return max(1, -(-(qty * (100 - eff) * runs) // 100))

    mats = sde.materials.get((bp, act), {})
    rows = []
    for mid, qty in mats.items():
        mname = sde.types[mid]["typeName"] if mid in sde.types else str(mid)
        amount = needed(qty, me)
        buildable = "Yes" if sde.is_buildable(mid) else "No"
        if show_waste:
            rows.append((mname, str(amount), str(amount - needed(qty, 10)), buildable))
        else:
            rows.append((mname, str(amount), buildable))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        f"ITEM: {sde.types[prod]['typeName']} ({prod})",
        f"Group: {cat} > {grp}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {sde.volume(prod)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {out_qty}",
        f"Run Time: {minutes}",
    ]
    if show_waste:
        lines.extend(render_table(rows, ("Item", "Quantity", "Waste", "Buildable")))
    else:
        lines.extend(render_table(rows))
    print("\n".join(lines))
    return 0


INVENTION = 8
REVERSE_ENGINEERING = 7
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)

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
RELIC_ORDER = ["Intact", "Malfunctioning", "Wrecked"]
RELIC_BASE = {"Intact": (0.26, 20), "Malfunctioning": (0.21, 10), "Wrecked": (0.14, 3)}


def sorted_decryptors():
    rest = sorted((d for d in DECRYPTORS if d[0] != "None"), key=lambda d: (d[0].lower(), d[0]))
    return [DECRYPTORS[0]] + rest


def relic_quality(name):
    for q in RELIC_ORDER:
        if name.startswith(q):
            return q
    return None


class InventionData:
    def __init__(self, sde):
        p = sde.path
        self.sources = {}  # invented blueprint -> list of (source bp, activity, runs)
        for r in read_csv(p, "industryActivityProducts.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            self.sources.setdefault(to_int(r["productTypeID"]), []).append(
                (to_int(r["typeID"]), act, to_int(r["quantity"], 0))
            )
        self.prob = {}
        for r in read_csv(p, "industryActivityProbabilities.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            try:
                val = float(r["probability"])
            except (TypeError, ValueError):
                continue
            self.prob[(to_int(r["typeID"]), act, to_int(r["productTypeID"]))] = val
        self.skills = {}
        for r in read_csv(p, "industryActivitySkills.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            lst = self.skills.setdefault((to_int(r["typeID"]), act), [])
            sid = to_int(r["skillID"])
            if sid not in lst:
                lst.append(sid)
        self.materials = {}
        for r in read_csv(p, "industryActivityMaterials.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            mats = self.materials.setdefault((to_int(r["typeID"]), act), {})
            mid = to_int(r["materialTypeID"])
            mats[mid] = mats.get(mid, 0) + to_int(r["quantity"], 0)


def resolve_invention(sde, inv, name):
    """Return (product_id, invented_blueprint_id) or None."""
    tid = sde.find_type(name)
    if tid is None:
        return None
    if tid in inv.sources:
        prods = sde.bp_products.get(tid, {}).get(MANUFACTURING) or sde.bp_products.get(tid, {}).get(REACTIONS)
        if prods:
            return prods[0][0], tid
    for bp, act in sde.sources_for(tid):
        if bp in inv.sources:
            return tid, bp
    if tid in sde.bp_products:
        prods = sde.bp_products[tid].get(MANUFACTURING) or []
        for prod, _ in prods:
            return prod, tid
    return None


def cell_row(values, widths):
    return "|" + "|".join(" " + v.ljust(w - 1) for v, w in zip(values, widths)) + "|"


def cmd_invention(args):
    sde = SDE(args.sde)
    inv = InventionData(sde)
    resolved = resolve_invention(sde, inv, args.name)
    if resolved is None:
        print(f"Error: no inventable item or blueprint named '{args.name}'", file=sys.stderr)
        return 1
    prod, target_bp = resolved
    if prod not in sde.types:
        print(f"Error: product type {prod} not found", file=sys.stderr)
        return 1
    srcs = [s for s in inv.sources.get(target_bp, []) if sde.is_published(s[0])]
    if not srcs:
        srcs = list(inv.sources.get(target_bp, []))
    if not srcs:
        print(f"Error: '{args.name}' cannot be invented", file=sys.stderr)
        return 1
    srcs.sort(key=lambda s: (0 if s[1] == INVENTION else 1, s[0]))
    tech = sde.tech_level(prod)
    relic_srcs = [s for s in srcs if relic_quality(sde.types.get(s[0], {}).get("typeName", "")) is not None]
    if tech not in ("Tech II", "Tech III"):
        tech = "Tech III" if relic_srcs and len(relic_srcs) == len(srcs) else "Tech II"
    is_t3 = tech == "Tech III"
    if is_t3 and relic_srcs:
        srcs = sorted(
            relic_srcs,
            key=lambda s: (
                RELIC_ORDER.index(relic_quality(sde.types[s[0]]["typeName"])),
                sde.types[s[0]]["typeName"].lower(),
            ),
        )
    primary = srcs[0]
    pbp, pact = primary[0], primary[1]

    def tname(i):
        return sde.types[i]["typeName"] if i in sde.types else str(i)

    mats = inv.materials.get((pbp, pact), {})
    datacores = sorted((tname(m) for m in mats), key=lambda n: (n.lower(), n))
    per_run = max(mats.values()) if mats else 0
    skill_ids = inv.skills.get((pbp, pact), [])
    skill_names = sorted((tname(s) for s in skill_ids), key=lambda n: (n.lower(), n))
    minutes = math.ceil(sde.activity_time.get((pbp, pact), 0) / 60)

    level = args.skill
    # Accumulate per skill (matches reference floating-point behaviour).
    skill_factor = 1
    for n in skill_names:
        if "Encryption" not in n:
            skill_factor += level / 30
    for n in skill_names:
        if "Encryption" in n:
            skill_factor += level / 40

    def fmt_prob(base, mult):
        p = base * skill_factor * (1 + mult / 100)
        p = min(1.0, max(0.0, p))
        return f"{p * 100:.2f}"

    cat, grp = sde.category_group(prod)
    lines = [
        f"ITEM: {tname(prod)} ({prod})",
        f"Group: {cat} > {grp}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {tname(pbp)} ({pbp})")
    lines += [
        f"Datacores: {', '.join(datacores)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]
    decs = sorted_decryptors()
    if is_t3:
        widths = [30, 33, 13, 6, 4, 4]
        lines.append(cell_row(["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"], widths))
        lines.append("|" + "|".join("-" * w for w in widths) + "|")
        for bp, act, _ in srcs:
            rname = tname(bp)
            q = relic_quality(rname)
            if q:
                base, runs = RELIC_BASE[q]
            else:
                base, runs = inv.prob.get((bp, act, target_bp), 0.0), _
            for dname, mult, dr, dme, dte in decs:
                lines.append(cell_row(
                    [rname, dname, fmt_prob(base, mult), str(runs + dr), str(2 + dme), str(4 + dte)], widths))
    else:
        widths = [33, 13, 6, 4, 4]
        base = inv.prob.get((pbp, pact, target_bp), 0.0)
        runs = primary[2]
        lines.append(cell_row(["Decryptor", "Probability", "Runs", "ME", "TE"], widths))
        lines.append("|" + "|".join("-" * w for w in widths) + "|")
        for dname, mult, dr, dme, dte in decs:
            lines.append(cell_row(
                [dname, fmt_prob(base, mult), str(runs + dr), str(2 + dme), str(4 + dte)], widths))
    print("\n".join(lines))
    return 0


def skill_level(value):
    try:
        v = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("skill must be an integer in [1,5]")
    if not 1 <= v <= 5:
        raise argparse.ArgumentTypeError("skill must be an integer in [1,5]")
    return v


def material_efficiency(value):
    msg = "material efficiency must be an integer in [0,10]"
    try:
        v = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(msg)
    if not 0 <= v <= 10:
        raise argparse.ArgumentTypeError(msg)
    return v


def time_efficiency(value):
    msg = "time efficiency must be an even integer in [0,20]"
    try:
        v = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(msg)
    if not 0 <= v <= 20 or v % 2:
        raise argparse.ArgumentTypeError(msg)
    return v


def main(argv=None):
    parser = argparse.ArgumentParser(description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint typeName")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--material-efficiency", "-me", dest="material_efficiency",
                   type=material_efficiency, default=0, help="Material efficiency 0-10")
    p.add_argument("--time-efficiency", "-te", dest="time_efficiency",
                   type=time_efficiency, default=0, help="Time efficiency, even 0-20")
    p.add_argument("--display-waste", "-waste", dest="display_waste", action="store_true",
                   help="Display waste due to non-max ME")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", nargs="+", help="Exact product or blueprint typeName")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--skill", type=skill_level, default=5, help="Skill level 1-5 (default 5)")
    args = parser.parse_args(argv)
    if args.command not in ("recipe", "invention"):
        parser.print_help()
        return 1
    args.name = " ".join(args.name)
    if args.command == "invention":
        return cmd_invention(args)
    return cmd_recipe(args)


if __name__ == "__main__":
    sys.exit(main())
