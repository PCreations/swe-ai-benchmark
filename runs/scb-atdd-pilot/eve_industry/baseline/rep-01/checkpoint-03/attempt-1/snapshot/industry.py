#!/usr/bin/env python3
"""EVE Online industry planning CLI based on the Static Data Export (SDE)."""

import argparse
import bz2
import csv
import math
import os
import sys
from fractions import Fraction
from decimal import Decimal, InvalidOperation

MANUFACTURING = 1
REVERSE_ENGINEERING = 7
INVENTION = 8
REACTIONS = 11
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)

csv.field_size_limit(sys.maxsize)


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if os.path.exists(path):
        fh = bz2.open(path, "rt", encoding="utf-8", newline="")
    else:
        plain = path[:-4] if path.endswith(".bz2") else path
        fh = open(plain, "r", encoding="utf-8", newline="")
    with fh:
        for row in csv.DictReader(fh):
            yield row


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
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        result = {}
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.split("#", 1)[0].rstrip()
                if not line.strip() or ":" not in line:
                    continue
                key, _, val = line.rpartition(":")
                key = key.strip().strip("'\"")
                val = val.strip().strip("'\"")
                try:
                    result[key] = float(val)
                except ValueError:
                    continue
        return result


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(row["typeID"])
            published = to_int(row.get("published")) == 1
            self.types[tid] = {
                "id": tid,
                "name": row["typeName"],
                "groupID": to_int(row["groupID"]),
                "volume": row.get("volume"),
                "marketGroupID": to_int(row.get("marketGroupID")),
                "published": published,
            }
            if published:
                self.name_to_id.setdefault(row["typeName"], tid)

        self.groups = {}
        for row in read_csv(path, "invGroups.csv.bz2"):
            self.groups[to_int(row["groupID"])] = (
                to_int(row["categoryID"]),
                row["groupName"],
            )
        self.categories = {}
        for row in read_csv(path, "invCategories.csv.bz2"):
            self.categories[to_int(row["categoryID"])] = row["categoryName"]
        self.market_groups = {}
        for row in read_csv(path, "invMarketGroups.csv.bz2"):
            self.market_groups[to_int(row["marketGroupID"])] = (
                to_int(row["parentGroupID"]),
                row["marketGroupName"],
            )
        self.meta_groups = {}
        for row in read_csv(path, "invMetaGroups.csv.bz2"):
            self.meta_groups[to_int(row["metaGroupID"])] = row["metaGroupName"]
        self.meta_types = {}
        for row in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta_types[to_int(row["typeID"])] = to_int(row["metaGroupID"])

        # blueprint -> {activity: [(product, qty)]}
        self.bp_products = {}
        # product -> [(blueprint, activity, qty)]
        self.product_sources = {}
        # invented blueprint -> [(source type, activity, runs)]
        self.invention_sources = {}
        for row in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(row["activityID"])
            bp = to_int(row["typeID"])
            prod = to_int(row["productTypeID"])
            qty = to_int(row["quantity"]) or 0
            if act in INVENTION_ACTIVITIES:
                self.invention_sources.setdefault(prod, []).append((bp, act, qty))
                continue
            if act not in ACTIVITY_NAMES:
                continue
            self.bp_products.setdefault(bp, {}).setdefault(act, []).append((prod, qty))
            self.product_sources.setdefault(prod, []).append((bp, act, qty))

        self.activity_time = {}
        for row in read_csv(path, "industryActivity.csv.bz2"):
            act = to_int(row["activityID"])
            if act in ACTIVITY_NAMES or act in INVENTION_ACTIVITIES:
                self.activity_time[(to_int(row["typeID"]), act)] = to_int(row["time"]) or 0

        self.materials = {}
        for row in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = to_int(row["activityID"])
            if act not in ACTIVITY_NAMES and act not in INVENTION_ACTIVITIES:
                continue
            key = (to_int(row["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (to_int(row["materialTypeID"]), to_int(row["quantity"]) or 0)
            )

        self.ship_volumes = load_ship_volumes(path)

        self.skills = {}
        self.probabilities = {}
        try:
            for row in read_csv(path, "industryActivitySkills.csv.bz2"):
                act = to_int(row["activityID"])
                if act in INVENTION_ACTIVITIES:
                    self.skills.setdefault((to_int(row["typeID"]), act), []).append(
                        (to_int(row["skillID"]), to_int(row.get("level")) or 0)
                    )
        except FileNotFoundError:
            pass
        try:
            for row in read_csv(path, "industryActivityProbabilities.csv.bz2"):
                act = to_int(row["activityID"])
                if act in INVENTION_ACTIVITIES:
                    try:
                        prob = float(row["probability"])
                    except (TypeError, ValueError):
                        continue
                    self.probabilities[
                        (to_int(row["typeID"]), act, to_int(row["productTypeID"]))
                    ] = prob
        except FileNotFoundError:
            pass

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def sources_for(self, product_id):
        """Blueprint sources for a product, published blueprints first."""
        srcs = self.product_sources.get(product_id, [])
        pub = [s for s in srcs if self.is_published(s[0])]
        chosen = pub or srcs
        return sorted(chosen, key=lambda s: (s[1] != MANUFACTURING, s[0]))

    def is_buildable(self, tid):
        return any(self.is_published(bp) for bp, _, _ in self.product_sources.get(tid, []))

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity, output_qty)."""
        tid = self.name_to_id.get(name)
        if tid is None:
            raise LookupError("Unknown item: %r" % name)
        if tid in self.bp_products:
            acts = self.bp_products[tid]
            act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
            prod, qty = acts[act][0]
            return prod, tid, act, qty
        srcs = self.sources_for(tid)
        if not srcs:
            raise LookupError("No recipe found for: %r" % name)
        bp, act, qty = srcs[0]
        return tid, bp, act, qty

    def group_line(self, tid):
        cat_id, group_name = self.groups.get(self.types[tid]["groupID"], (None, "Unknown"))
        return self.categories.get(cat_id, "Unknown"), group_name

    def market_path(self, tid):
        mg = self.types[tid]["marketGroupID"]
        parts = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            parent, name = self.market_groups[mg]
            parts.append(name)
            mg = parent
        if not parts:
            return "None"
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg) if mg is not None else None
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, tid):
        category, group = self.group_line(tid)
        if category == "Ship" and group in self.ship_volumes:
            return "%.2f" % float(self.ship_volumes[group])
        return format_volume(self.types[tid]["volume"])


def format_volume(raw):
    try:
        d = Decimal(str(raw))
    except (InvalidOperation, TypeError):
        return "0.0"
    s = format(d.normalize(), "f")
    if "." not in s:
        s += ".0"
    return s


def cmd_recipe(args):
    sde = SDE(args.sde)
    try:
        product, bp, act, qty = sde.resolve(args.name)
    except LookupError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1

    category, group = sde.group_line(product)
    me = args.material_efficiency
    te = args.time_efficiency
    seconds = sde.activity_time.get((bp, act), 0)
    seconds = Fraction(seconds) * (100 - te) / 100
    minutes = int(math.ceil(seconds / 60))

    def needed(base_qty, eff):
        if act != MANUFACTURING:
            eff = 0
        return int(math.ceil(max(1, Fraction(base_qty) * (100 - eff) / 100 * 1)))

    mats = []
    for mid, mqty in sde.materials.get((bp, act), []):
        mname = sde.types[mid]["name"] if mid in sde.types else str(mid)
        amount = needed(mqty, me)
        waste = amount - needed(mqty, 10)
        mats.append((mname, amount, waste, "Yes" if sde.is_buildable(mid) else "No"))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))

    lines = [
        "ITEM: %s (%d)" % (sde.types[product]["name"], product),
        "Group: %s > %s" % (category, group),
        "Market Group: %s" % sde.market_path(product),
        "Tech Level: %s" % sde.tech_level(product),
        "Volume: %s" % sde.volume(product),
        "",
        "Recipe:",
        "Activity: %s" % ACTIVITY_NAMES[act],
        "Output Quantity: %d" % qty,
        "Run Time: %d" % minutes,
    ]
    if args.display_waste:
        lines += ["| Item | Quantity | Waste | Buildable |", "|:-:|:---:|:---:|---:|"]
    else:
        lines += ["| Item | Quantity | Buildable |", "|:-:|:---:|---:|"]
    for mname, mqty, waste, buildable in mats:
        if args.display_waste:
            lines.append("| %s | %d | %d | %s |" % (mname, mqty, waste, buildable))
        else:
            lines.append("| %s | %d | %s |" % (mname, mqty, buildable))
    print("\n".join(lines))
    return 0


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
RELICS = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]
BASE_ME = 2
BASE_TE = 4


def _decryptor_rows():
    rows = list(DECRYPTORS)
    rows.sort(key=lambda d: (d[0] != "None", d[0].lower(), d[0]))
    return rows


def _chance(base, science_levels, encryption, mult):
    skill_factor = 1
    for level in science_levels:
        skill_factor += level / 30.0
    skill_factor += encryption / 40.0
    p = base * skill_factor * (1 + mult / 100.0)
    return min(1.0, max(0.0, p))


def _fmt_prob(p):
    return "%.2f" % (p * 100.0)


def cmd_invention(args):
    sde = SDE(args.sde)
    name = args.name
    tid = sde.name_to_id.get(name)
    if tid is None:
        print("Error: Unknown item: %r" % name, file=sys.stderr)
        return 1
    # Resolve to product + T2/T3 blueprint
    if tid in sde.bp_products or tid in sde.invention_sources:
        bp = tid
        acts = sde.bp_products.get(bp, {})
        prods = acts.get(MANUFACTURING) or acts.get(REACTIONS) or []
        if not prods:
            print("Error: No product for blueprint %r" % name, file=sys.stderr)
            return 1
        product = prods[0][0]
    else:
        product = tid
        bps = [b for b, a, _ in sde.sources_for(product) if b in sde.invention_sources]
        if not bps:
            print("Error: %r cannot be invented" % name, file=sys.stderr)
            return 1
        bp = bps[0]
    sources = sde.invention_sources.get(bp, [])
    pub = [s for s in sources if sde.is_published(s[0])]
    sources = sorted(pub or sources, key=lambda s: (s[1] != INVENTION, s[0]))
    if not sources:
        print("Error: %r cannot be invented" % name, file=sys.stderr)
        return 1

    tech = sde.tech_level(product)
    if tech not in ("Tech II", "Tech III"):
        relic_like = any(
            sde.types.get(s[0], {}).get("name", "").split(" ")[0] in [r[0] for r in RELICS]
            and s[0] not in sde.bp_products
            for s in sources
        )
        tech = "Tech III" if relic_like else "Tech II"
    skill = args.skill

    first_src, first_act, _ = sources[0]
    mats = sde.materials.get((first_src, first_act), [])
    datacores = sorted(
        {sde.types[m]["name"] if m in sde.types else str(m) for m, _ in mats},
        key=lambda n: (n.lower(), n),
    )
    per_run = mats[0][1] if mats else 0
    skill_ids = sde.skills.get((first_src, first_act), [])
    skill_names = sorted(
        {sde.types[s]["name"] if s in sde.types else str(s) for s, _ in skill_ids},
        key=lambda n: (n.lower(), n),
    )
    n_enc = sum(1 for n in skill_names if "Encryption Methods" in n)
    n_sci = len(skill_names) - n_enc
    science_sum = [skill] * n_sci
    encryption = skill if n_enc else 0
    seconds = sde.activity_time.get((first_src, first_act), 0)
    minutes = int(math.ceil(seconds / 60.0))

    category, group = sde.group_line(product)
    lines = [
        "ITEM: %s (%d)" % (sde.types[product]["name"], product),
        "Group: %s > %s" % (category, group),
        "Market Group: %s" % sde.market_path(product),
        "Tech Level: %s" % tech,
        "",
        "Invention:",
    ]
    if tech == "Tech II":
        lines.append("Base: %s (%d)" % (sde.types[first_src]["name"], first_src))
    lines += [
        "Datacores: %s" % ", ".join(datacores),
        "Required Per Run: %d" % per_run,
        "Skills: %s" % ", ".join(skill_names),
        "Time: %d" % minutes,
        "Probabilities:",
    ]
    if tech == "Tech II":
        base = sde.probabilities.get((first_src, first_act, bp), 0.0)
        base_runs = sources[0][2]
        lines.append("| Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|---------------------------------|-------------|------|----|----|")
        for dname, mult, r, me, te in _decryptor_rows():
            p = _chance(base, science_sum, encryption, mult)
            lines.append("| %-32s| %-12s| %-5s| %-3s| %-3s|" % (
                dname, _fmt_prob(p), base_runs + r, BASE_ME + me, BASE_TE + te))
    else:
        relics = []
        for src, act, _ in sources:
            rname = sde.types.get(src, {}).get("name", str(src))
            for idx, (prefix, rbase, rruns) in enumerate(RELICS):
                if rname.startswith(prefix):
                    relics.append((idx, rname.lower(), rname, rbase, rruns))
                    break
        relics.sort()
        lines.append("| Invented From                | Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|------------------------------|---------------------------------|-------------|------|----|----|")
        for _, _, rname, rbase, rruns in relics:
            for dname, mult, r, me, te in _decryptor_rows():
                p = _chance(rbase, science_sum, encryption, mult)
                lines.append("| %-29s| %-32s| %-12s| %-5s| %-3s| %-3s|" % (
                    rname, dname, _fmt_prob(p), rruns + r, BASE_ME + me, BASE_TE + te))
    print("\n".join(lines))
    return 0


def _me_value(text):
    try:
        v = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("ME must be an integer in [0,10]")
    if not 0 <= v <= 10:
        raise argparse.ArgumentTypeError("ME must be an integer in [0,10]")
    return v


def _te_value(text):
    try:
        v = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("TE must be an even integer in [0,20]")
    if not 0 <= v <= 20 or v % 2:
        raise argparse.ArgumentTypeError("TE must be an even integer in [0,20]")
    return v


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--material-efficiency", "-me", dest="material_efficiency",
                   type=_me_value, default=0, help="Material efficiency 0-10")
    p.add_argument("--time-efficiency", "-te", dest="time_efficiency",
                   type=_te_value, default=0, help="Time efficiency, even 0-20")
    p.add_argument("--display-waste", "-waste", dest="display_waste",
                   action="store_true", help="Show waste column")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--skill", type=int, default=5, choices=range(1, 6), help="Skill level 1-5")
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
