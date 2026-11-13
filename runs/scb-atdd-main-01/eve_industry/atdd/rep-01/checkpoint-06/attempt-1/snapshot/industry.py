#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import io
import math
import os
import sys

MANUFACTURING = 1
REACTIONS = 11
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (REVERSE_ENGINEERING, INVENTION)
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = ("Tech I", "Tech II", "Tech III")
SHIP_CATEGORY = "Ship"


def _none(value):
    if value is None:
        return None
    value = value.strip()
    return None if value in ("", "None") else value


def _int(value):
    value = _none(value)
    return None if value is None else int(float(value))


def read_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    if not os.path.exists(path) and name.endswith(".bz2"):
        plain = path[:-4]
        if os.path.exists(plain):
            path = plain
    if path.endswith(".bz2"):
        with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def read_simple_yaml(path):
    """Parse a simple `key: value` YAML mapping (no external dependency).

    One level of nesting is supported: indented keys below a key without a
    value are stored as ``parent.child``.
    """
    result = {}
    if not os.path.exists(path):
        return result
    parent = None
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split(" #")[0].rstrip() if not raw.lstrip().startswith("#") else ""
            if not line.strip() or ":" not in line:
                continue
            indented = line.startswith((" ", "\t"))
            if indented and parent is None:
                continue
            key, _, value = line.rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            if not indented:
                parent = None
                if value == "":
                    parent = key
                    continue
            elif parent is not None:
                key = parent + "." + key
            try:
                result[key] = float(value)
            except ValueError:
                continue
    return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = sde_dir
        self.types = {}
        for row in read_csv(sde_dir, "invTypes.csv.bz2"):
            tid = int(row["typeID"])
            self.types[tid] = {
                "id": tid,
                "name": row["typeName"],
                "group": _int(row.get("groupID")),
                "volume": row.get("volume"),
                "published": _int(row.get("published")) == 1,
                "market": _int(row.get("marketGroupID")),
            }
        self.groups = {}
        for row in read_csv(sde_dir, "invGroups.csv.bz2"):
            self.groups[int(row["groupID"])] = (row["groupName"], _int(row.get("categoryID")))
        self.categories = {
            int(r["categoryID"]): r["categoryName"]
            for r in read_csv(sde_dir, "invCategories.csv.bz2")
        }
        self.market_groups = {}
        for row in read_csv(sde_dir, "invMarketGroups.csv.bz2"):
            self.market_groups[int(row["marketGroupID"])] = (
                row["marketGroupName"],
                _int(row.get("parentGroupID")),
            )
        meta_groups = {
            int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(sde_dir, "invMetaGroups.csv.bz2")
        }
        self.meta = {}
        for row in read_csv(sde_dir, "invMetaTypes.csv.bz2"):
            mg = _int(row.get("metaGroupID"))
            if mg is not None:
                self.meta[int(row["typeID"])] = meta_groups.get(mg)

        self.times = {}
        for row in read_csv(sde_dir, "industryActivity.csv.bz2"):
            self.times[(int(row["typeID"]), int(row["activityID"]))] = _int(row["time"]) or 0

        # blueprint -> {activity: (product, qty)} ; product -> [(blueprint, activity)]
        self.bp_products = {}
        self.product_bps = {}
        for row in read_csv(sde_dir, "industryActivityProducts.csv.bz2"):
            act = int(row["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod = int(row["typeID"]), int(row["productTypeID"])
            qty = _int(row["quantity"]) or 0
            self.bp_products.setdefault(bp, {}).setdefault(act, (prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))

        self.materials = {}
        for row in read_csv(sde_dir, "industryActivityMaterials.csv.bz2"):
            act = int(row["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(row["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(row["materialTypeID"]), _int(row["quantity"]) or 0)
            )

        # Invention / reverse engineering data.
        self.inv_sources = {}  # invented blueprint -> [(source type, activity, runs)]
        for row in read_csv(sde_dir, "industryActivityProducts.csv.bz2"):
            act = int(row["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            self.inv_sources.setdefault(int(row["productTypeID"]), []).append(
                (int(row["typeID"]), act, _int(row["quantity"]) or 0)
            )
        self.inv_probs = {}
        for row in read_csv(sde_dir, "industryActivityProbabilities.csv.bz2"):
            act = int(row["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            key = (int(row["typeID"]), act, int(row["productTypeID"]))
            self.inv_probs[key] = float(row["probability"])
        self.inv_materials = {}
        for row in read_csv(sde_dir, "industryActivityMaterials.csv.bz2"):
            act = int(row["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            self.inv_materials.setdefault((int(row["typeID"]), act), []).append(
                (int(row["materialTypeID"]), _int(row["quantity"]) or 0)
            )
        self.inv_skills = {}
        for row in read_csv(sde_dir, "industryActivitySkills.csv.bz2"):
            act = int(row["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            self.inv_skills.setdefault((int(row["typeID"]), act), []).append(int(row["skillID"]))

        self.ship_volumes = read_simple_yaml(os.path.join(sde_dir, "ship_volumes.yaml"))

    # -- helpers ---------------------------------------------------------
    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def find_by_name(self, name):
        matches = sorted(t["id"] for t in self.types.values() if t["name"] == name and t["published"])
        return matches

    def blueprints_for(self, product):
        """Published blueprints producing `product`, sorted deterministically."""
        found = [
            (bp, act)
            for bp, act in self.product_bps.get(product, [])
            if self.is_published(bp)
        ]
        return sorted(set(found), key=lambda x: (x[1], x[0]))

    def is_buildable(self, tid):
        return bool(self.blueprints_for(tid))

    def group_info(self, tid):
        t = self.types[tid]
        gname, cat = self.groups.get(t["group"], ("Unknown", None))
        return self.categories.get(cat, "Unknown"), gname

    def market_path(self, tid):
        mg = self.types[tid]["market"]
        path, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            name, parent = self.market_groups[mg]
            path.append(name)
            mg = parent
        return " > ".join(reversed(path)) if path else "None"

    def tech_level(self, tid):
        level = self.meta.get(tid)
        return level if level in TECH_LEVELS else "Tech I"

    def volume(self, tid):
        category, group = self.group_info(tid)
        if category == SHIP_CATEGORY and group in self.ship_volumes:
            return "%.2f" % self.ship_volumes[group]
        raw = _none(self.types[tid]["volume"]) or "0"
        value = float(raw)
        text = ("%.10f" % value).rstrip("0")
        if text.endswith("."):
            text += "0"
        return text

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity) for a product or blueprint name."""
        ids = self.find_by_name(name)
        if not ids:
            raise LookupError("No published item named %r" % name)
        # Prefer interpreting the name as a blueprint if it is one.
        for tid in ids:
            acts = self.bp_products.get(tid)
            if acts:
                act = min(acts)
                prod = acts[act][0]
                return prod, tid, act
        for tid in ids:
            bps = self.blueprints_for(tid)
            if bps:
                bp, act = bps[0]
                return tid, bp, act
        raise LookupError("No manufacturing or reaction recipe for %r" % name)


DECRYPTORS = [
    # name, probability multiplier %, runs, me, te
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
RELIC_QUALITIES = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]
BASE_ME, BASE_TE = 2, 4


def relic_quality(name):
    """Return (sort index, base chance, base runs) for a relic name, or None."""
    words = name.split()
    for idx, (quality, chance, runs) in enumerate(RELIC_QUALITIES):
        if quality in words:
            return idx, chance, runs
    return None


def success_chance(base, science_levels, encryption_level, multiplier):
    # Each science skill contributes level/30, accumulated term by term; the
    # float evaluation order determines how exact-half values round.
    factor = 1.0
    for lvl in science_levels:
        factor += lvl / 30.0
    factor += encryption_level / 40.0
    p = base * factor * (1 + multiplier / 100.0)
    return max(0.0, min(1.0, p))


def fmt_prob(p):
    return "%.2f" % round(p * 100.0, 2)


def resolve_invention(sde, name):
    """Return (product_id, invented_blueprint_id) for a product or blueprint name."""
    ids = sde.find_by_name(name)
    if not ids:
        raise LookupError("No published item named %r" % name)
    for tid in ids:
        if tid in sde.inv_sources and MANUFACTURING in sde.bp_products.get(tid, {}):
            return sde.bp_products[tid][MANUFACTURING][0], tid
    for tid in ids:
        for bp, act in sde.blueprints_for(tid):
            if act == MANUFACTURING and bp in sde.inv_sources:
                return tid, bp
    raise LookupError("No invention or reverse engineering source for %r" % name)


def _sorted_names(names):
    return sorted(set(names), key=lambda n: (n.lower(), n))


def cmd_invention(args):
    sde = SDE(args.sde)
    try:
        product, target_bp = resolve_invention(sde, args.name)
    except LookupError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1

    def name_of(tid):
        return sde.types[tid]["name"] if tid in sde.types else str(tid)

    all_sources = sde.inv_sources[target_bp]
    sources = [s for s in all_sources if sde.is_published(s[0])] or list(all_sources)
    sources = sorted(set(sources), key=lambda s: (s[1], s[0]))
    relic_sources = [s for s in sources if relic_quality(name_of(s[0])) is not None]
    tech = sde.tech_level(product)
    if tech not in ("Tech II", "Tech III"):
        tech = "Tech III" if relic_sources and len(relic_sources) == len(sources) else "Tech II"
    is_t3 = tech == "Tech III"
    if is_t3 and relic_sources:
        sources = relic_sources
    elif not is_t3:
        sources = [s for s in sources if s not in relic_sources] or sources
    primary, act, _ = sources[0]

    mats = sde.inv_materials.get((primary, act), [])
    datacores = [(m, q) for m, q in mats if name_of(m).startswith("Datacore")] or mats
    dc_names = _sorted_names(name_of(m) for m, _ in datacores)
    per_run = datacores[0][1] if datacores else 0

    skill_ids = sorted(set(sde.inv_skills.get((primary, act), [])))
    skill_names = _sorted_names(name_of(s) for s in skill_ids)
    level = args.skill
    science = [level for s in skill_ids if "Encryption Methods" not in name_of(s)]
    encryption = level if any("Encryption Methods" in name_of(s) for s in skill_ids) else 0

    minutes = int(math.ceil(sde.times.get((primary, act), 0) / 60.0))

    category, group = sde.group_info(product)
    out = [
        "ITEM: %s (%d)" % (name_of(product), product),
        "Group: %s > %s" % (category, group),
        "Market Group: %s" % sde.market_path(product),
        "Tech Level: %s" % tech,
        "",
        "Invention:",
    ]
    if not is_t3:
        out.append("Base: %s (%d)" % (name_of(primary), primary))
    out.extend([
        "Datacores: %s" % ", ".join(dc_names),
        "Required Per Run: %d" % per_run,
        "Skills: %s" % ", ".join(skill_names),
        "Time: %d" % minutes,
        "Probabilities:",
    ])

    def stats(base, runs, decryptor):
        dname, mult, druns, dme, dte = decryptor
        p = success_chance(base, science, encryption, mult)
        return "| %-32s| %-12s| %-5s| %-3s| %-3s|" % (
            dname, fmt_prob(p), runs + druns, BASE_ME + dme, BASE_TE + dte)

    if is_t3:
        out.append("| %-29s| %-32s| Probability | Runs | ME | TE |" % ("Invented From", "Decryptor"))
        out.append("|" + "-" * 30 + "|" + "-" * 33 + "|-------------|------|----|----|")
        relics = []
        for src, _, _ in sources:
            rname = name_of(src)
            idx, base, runs = relic_quality(rname)
            relics.append((idx, rname.lower(), rname, base, runs))
        relics.sort()
        for _, _, rname, base, runs in relics:
            for dec in DECRYPTORS:
                out.append("| %-29s" % rname + stats(base, runs, dec))
    else:
        base = sde.inv_probs.get((primary, act, target_bp), 0.0)
        runs = sources[0][2]
        out.append("| %-32s| Probability | Runs | ME | TE |" % "Decryptor")
        out.append("|" + "-" * 33 + "|-------------|------|----|----|")
        for dec in DECRYPTORS:
            out.append(stats(base, runs, dec))
    sys.stdout.write("\n".join(out) + "\n")
    return 0


def format_table(rows, header=("Item", "Quantity", "Buildable")):
    n = len(header)
    widths = [max([len(header[i])] + [len(r[i]) for r in rows]) for i in range(n)]
    lines = ["| " + " | ".join(header[i].ljust(widths[i]) for i in range(n)) + " |"]
    lines.append("|" + "|".join(":" + "-" * widths[i] + ":" for i in range(n)) + "|")
    for r in rows:
        lines.append("| " + " | ".join(r[i].ljust(widths[i]) for i in range(n)) + " |")
    return lines


def _ceil_div(a, b):
    return -((-a) // b)


def me_quantity(qty, me, runs=1):
    """ceil(max(1, qty * (1 - ME/100) * runs)) using exact integer arithmetic."""
    return max(1, _ceil_div(qty * (100 - me) * runs, 100))


def te_minutes(seconds, te):
    """Run time in whole minutes (rounded up) after applying TE to the seconds."""
    return _ceil_div(seconds * (100 - te), 100 * 60)


def _bounded_int(lo, hi, even=False):
    def parse(text):
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError("invalid integer: %r" % text)
        if not lo <= value <= hi:
            raise argparse.ArgumentTypeError("must be in range [%d,%d]" % (lo, hi))
        if even and value % 2:
            raise argparse.ArgumentTypeError("must be an even integer")
        return value
    return parse


def cmd_recipe(args):
    sde = SDE(args.sde)
    try:
        product, bp, act = sde.resolve(args.name)
    except LookupError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1
    if product not in sde.types:
        print("Error: product %d not found in invTypes" % product, file=sys.stderr)
        return 1
    category, group = sde.group_info(product)
    qty = sde.bp_products[bp][act][1]
    seconds = sde.times.get((bp, act), 0)
    minutes = te_minutes(seconds, getattr(args, "time_efficiency", 0) or 0)
    # Material efficiency only applies to manufacturing jobs, not reactions.
    me = (getattr(args, "material_efficiency", 0) or 0) if act == MANUFACTURING else 0
    best_me = 10 if act == MANUFACTURING else 0
    waste = bool(getattr(args, "display_waste", False))

    rows = []
    for mat, mqty in sde.materials.get((bp, act), []):
        mname = sde.types[mat]["name"] if mat in sde.types else str(mat)
        need = me_quantity(mqty, me)
        row = [mname, str(need)]
        if waste:
            row.append(str(need - me_quantity(mqty, best_me)))
        row.append("Yes" if sde.is_buildable(mat) else "No")
        rows.append(tuple(row))
    rows.sort(key=lambda r: (r[0].lower(), r[0], int(r[1])))
    header = ("Item", "Quantity", "Waste", "Buildable") if waste else ("Item", "Quantity", "Buildable")

    out = [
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
    out.extend(format_table(rows, header))
    sys.stdout.write("\n".join(out) + "\n")
    return 0


DECRYPTOR_BY_NAME = {d[0]: d for d in DECRYPTORS}


def _fmt_decimal(value):
    """Render a Decimal as plain text with at least one fractional digit."""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0")
        if text.endswith("."):
            text += "0"
    else:
        text += ".0"
    return text


def _round_half_up(frac, places=2):
    from decimal import Decimal, ROUND_HALF_UP
    dec = Decimal(frac.numerator) / Decimal(frac.denominator)
    return dec.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def parse_build_string(sde, text):
    """Parse a build string into a dict describing the requested build."""
    import re
    tokens = text.split()
    count = 1
    if tokens and re.fullmatch(r"[xX]\d+", tokens[-1]):
        count = int(tokens[-1][1:])
        tokens = tokens[:-1]
    if not tokens:
        raise ValueError("Empty build string")
    rest = " ".join(tokens)

    def known(name):
        return bool(sde.find_by_name(name))

    # Invention / reverse engineering: ... <runs> <Decryptor|None> [<Relic>]
    dec_alt = "|".join(re.escape(d[0]) for d in sorted(DECRYPTORS, key=lambda d: -len(d[0])))
    m = re.fullmatch(r"(?P<name>.+) (?P<runs>\d+) (?P<dec>%s)(?: (?P<relic>.+))?" % dec_alt, rest)
    if m and known(m.group("name")):
        return {"kind": "invention", "name": m.group("name"), "runs": int(m.group("runs")),
                "decryptor": DECRYPTOR_BY_NAME[m.group("dec")], "relic": m.group("relic"),
                "count": count}
    m = re.fullmatch(r"(?P<name>.+) (?P<runs>\d+) (?P<me>\d+) (?P<te>\d+)", rest)
    if m and known(m.group("name")):
        return {"kind": "normal", "name": m.group("name"), "runs": int(m.group("runs")),
                "me": int(m.group("me")), "te": int(m.group("te")), "count": count}
    m = re.fullmatch(r"(?P<name>.+) (?P<runs>\d+)", rest)
    if m and known(m.group("name")):
        return {"kind": "normal", "name": m.group("name"), "runs": int(m.group("runs")),
                "me": 0, "te": 0, "count": count}
    if known(rest):
        return {"kind": "normal", "name": rest, "runs": 1, "me": 0, "te": 0, "count": count}
    raise ValueError("Could not parse build string %r" % text)


def plan_invention(sde, build, skill):
    """Return (blueprint, product, me, te, purchases) for an invention build."""
    product, target_bp = resolve_invention(sde, build["name"])

    def name_of(tid):
        return sde.types[tid]["name"] if tid in sde.types else str(tid)

    sources = sorted(set(sde.inv_sources[target_bp]), key=lambda s: (s[1], s[0]))
    relic = build.get("relic")
    if relic:
        chosen = [s for s in sources if name_of(s[0]) == relic]
        if not chosen:
            raise LookupError("%r cannot be reverse engineered into %s" % (relic, name_of(target_bp)))
    else:
        published = [s for s in sources if sde.is_published(s[0])] or sources
        chosen = [s for s in published if relic_quality(name_of(s[0])) is None] or published
    source, act, base_runs = chosen[0]

    dname, mult, druns, dme, dte = build["decryptor"]
    skill_ids = sorted(set(sde.inv_skills.get((source, act), [])))
    science = [skill for s in skill_ids if "Encryption Methods" not in name_of(s)]
    encryption = skill if any("Encryption Methods" in name_of(s) for s in skill_ids) else 0
    base = sde.inv_probs.get((source, act, target_bp))
    if base is None:
        rq = relic_quality(name_of(source))
        base = rq[1] if rq else 0.0
    p = success_chance(base, science, encryption, mult)
    if p <= 0:
        raise ValueError("Invention success chance is zero")

    max_runs = max(1, base_runs + druns)
    total_runs = build["runs"] * build["count"]
    bpcs = _ceil_div(total_runs, max_runs)
    attempts = int(math.ceil(round(bpcs / p, 9)))

    purchases = {}
    for mat, qty in sde.inv_materials.get((source, act), []):
        purchases[mat] = purchases.get(mat, 0) + qty * attempts
    if dname != "None":
        dec_ids = sde.find_by_name(dname)
        if dec_ids:
            purchases[dec_ids[0]] = purchases.get(dec_ids[0], 0) + attempts
    if relic or relic_quality(name_of(source)) is not None:
        purchases[source] = purchases.get(source, 0) + attempts
    return target_bp, product, BASE_ME + dme, BASE_TE + dte, purchases, max_runs


CAPITAL_SHIP_GROUPS = {
    "Capital Industrial Ship", "Carrier", "Dreadnought", "Lancer Dreadnought", "Force Auxiliary",
    "Freighter", "Supercarrier", "Titan",
}


def plan_settings(config):
    """Extract the build-all settings (split threshold, component ME/TE) from a config."""
    from fractions import Fraction
    split = config.get("split_days", 3.0)
    split = Fraction(str(split)) if split is not None else Fraction(3)
    limit = min(Fraction(30), split)
    me = int(config.get("component_bpo_defaults.me", 10))
    te = int(config.get("component_bpo_defaults.te", 20))
    return {"limit": limit, "me": me, "te": te}


def split_runs(n, days_per_run, limit):
    """Split `n` runs into [(runs, count)] so no multi-run job reaches `limit` days."""
    if n <= 1 or days_per_run <= 0 or n * days_per_run < limit:
        return [(n, 1)]
    # Largest number of runs that stays strictly below the threshold.
    max_runs = max(1, _ceil_div(limit.numerator * days_per_run.denominator,
                                limit.denominator * days_per_run.numerator) - 1)
    if n <= max_runs:
        return [(n, 1)]
    t = _ceil_div(n, max_runs)
    base, extra = n // t, n % t
    if base + 1 == max_runs and extra > t / 2 and n // (t + 1) + 1 < max_runs:
        t += 1
        base, extra = n // t, n % t
    out = []
    if extra:
        out.append((base + 1, extra))
    if t - extra and base > 0:
        out.append((base, t - extra))
    return out


def is_t1_capital(sde, tid):
    category, group = sde.group_info(tid)
    return category == SHIP_CATEGORY and group in CAPITAL_SHIP_GROUPS and sde.tech_level(tid) == "Tech I"


def parse_item_list(sde, path):
    """Parse a stock/target file of `{Item Name} {Quantity} [anything]` lines.

    Returns {type_id: quantity}; duplicate lines are summed.
    """
    import re
    result = {}
    if not path:
        return result
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    number = re.compile(r"\d[\d,_]*(?:\.\d+)?")
    for lineno, raw in enumerate(text.splitlines(), 1):
        tokens = raw.split()
        if len(tokens) < 2:
            continue
        found = None
        fallback = None
        for i in range(1, len(tokens)):
            if not number.fullmatch(tokens[i]):
                continue
            name = " ".join(tokens[:i])
            qty = int(float(tokens[i].replace(",", "").replace("_", "")))
            if fallback is None:
                fallback = (name, qty)
            ids = sde.find_by_name(name)
            if ids:
                found = (ids[0], qty)
                break
        if found is None:
            if fallback is not None:
                print("Warning: %s:%d: unknown item %r ignored" % (path, lineno, fallback[0]),
                      file=sys.stderr)
            continue
        tid, qty = found
        result[tid] = result.get(tid, 0) + qty
    return result


def is_inventable(sde, tid, bp):
    return bp in sde.inv_sources and sde.tech_level(tid) in ("Tech II", "Tech III")


def plan_production(sde, main, settings, stock, targets, recurse, skill):
    """Plan the main job plus every built item (components and stock targets).

    `main` holds bp, act, me, te, runs, count, split, extra (purchases from
    invention).  When `recurse` is true, every buildable material is built;
    otherwise only buildable target items are built.

    Returns (jobs, rows) where jobs is [(name, runs, count, days)] and rows
    maps type id -> (to_buy, start, end).
    """
    from fractions import Fraction
    te_bonus, limit = settings["te_bonus"], settings["limit"]
    jobs, days, need, produced = {}, {}, {}, {}

    def recipe(tid):
        bps = sde.blueprints_for(tid)
        return bps[0] if bps else None

    def built(tid):
        return recipe(tid) is not None and (recurse or tid in targets)

    def consume(tid, amount):
        need[tid] = need.get(tid, 0) + amount

    def run_jobs(bpid, activity, j_me, j_te, job_list, split=True):
        if activity != MANUFACTURING:
            j_me = 0
        seconds = sde.times.get((bpid, activity), 0)
        dpr = Fraction(seconds * (100 - j_te) * (100 - te_bonus), 100 * 100 * 86400)
        name = sde.types[bpid]["name"]
        for r, c in job_list:
            if r <= 0 or c <= 0:
                continue
            pieces = split_runs(r, dpr, limit) if split else [(r, 1)]
            for sr, sc in pieces:
                key = (name, sr)
                jobs[key] = jobs.get(key, 0) + sc * c
                days[key] = dpr * sr
                for mat, qty in sde.materials.get((bpid, activity), []):
                    consume(mat, max(sr, _ceil_div(qty * (100 - j_me) * sr, 100)) * sc * c)

    # Topological order of built items (consumers before producers).
    order, state = [], {}

    def visit(tid):
        if state.get(tid) == 2:
            return
        if state.get(tid) == 1:
            raise ValueError("Cyclic recipe involving %s" % sde.types[tid]["name"])
        state[tid] = 1
        for mat, _ in sde.materials.get(recipe(tid), []):
            if built(mat):
                visit(mat)
        state[tid] = 2
        order.append(tid)

    for mat, _ in sde.materials.get((main["bp"], main["act"]), []):
        if built(mat):
            visit(mat)
    for tid in sorted(targets):
        if built(tid):
            visit(tid)
    order.reverse()
    built_set = set(order)

    for mat, qty in main.get("extra", {}).items():
        consume(mat, qty)
    run_jobs(main["bp"], main["act"], main["me"], main["te"],
             [(main["runs"], main["count"])], split=main["split"])

    for tid in order:
        demand = need.get(tid, 0) + targets.get(tid, 0) - stock.get(tid, 0)
        if demand <= 0:
            continue
        cbp, cact = recipe(tid)
        out_qty = sde.bp_products[cbp][cact][1] or 1
        total = _ceil_div(demand, out_qty)
        produced[tid] = produced.get(tid, 0) + total * out_qty
        if tid in targets and cact == MANUFACTURING and is_inventable(sde, tid, cbp):
            build = {"name": sde.types[tid]["name"], "runs": total, "count": 1,
                     "decryptor": DECRYPTOR_BY_NAME["None"], "relic": None}
            inv_bp, _, i_me, i_te, inv_buy, max_runs = plan_invention(sde, build, skill)
            for mat, qty in inv_buy.items():
                consume(mat, qty)
            chunks = [(max_runs, total // max_runs), (total % max_runs, 1)]
            run_jobs(inv_bp, MANUFACTURING, i_me, i_te, chunks)
            continue
        if cact != MANUFACTURING or is_t1_capital(sde, tid):
            c_me, c_te = 0, 0
        else:
            c_me, c_te = settings["me"], settings["te"]
        run_jobs(cbp, cact, c_me, c_te, [(total, 1)])

    rows = {}
    for tid in set(need) | set(targets) | set(produced):
        start, consumed = stock.get(tid, 0), need.get(tid, 0)
        if tid in built_set:
            buy, prod = 0, produced.get(tid, 0)
        else:
            buy, prod = max(0, consumed + targets.get(tid, 0) - start), 0
        end = start + prod + buy - consumed
        if not (consumed > 0 or prod > 0 or buy > 0):
            continue
        if buy > 0 or end > 0 or start > 0:
            rows[tid] = (buy, start, end)

    job_list = [(name, r, c, _round_half_up(days[(name, r)])) for (name, r), c in jobs.items()]
    return job_list, rows


def cmd_plan(args):
    from decimal import Decimal
    sde = SDE(args.sde)
    config = read_simple_yaml(args.config)
    te_bonus = int(config.get("te_bonus", 0))
    skill = int(config.get("invention_skill", 3))
    try:
        stock = parse_item_list(sde, getattr(args, "stocks", None))
        targets = parse_item_list(sde, getattr(args, "targets", None))
        build = parse_build_string(sde, args.build)
        extra = {}
        if build["kind"] == "invention":
            bp, product, me, te, extra, _ = plan_invention(sde, build, skill)
            act = MANUFACTURING
        else:
            product, bp, act = sde.resolve(build["name"])
            me, te = build["me"], build["te"]
        if act != MANUFACTURING:
            me = 0
        settings = plan_settings(config)
        settings["te_bonus"] = te_bonus
        recurse = bool(getattr(args, "build_all", False))
        main_job = {"bp": bp, "act": act, "me": me, "te": te, "runs": build["runs"],
                    "count": build["count"], "split": recurse, "extra": extra}
        jobs, rows = plan_production(sde, main_job, settings, stock, targets, recurse, skill)
    except (LookupError, ValueError, OSError) as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1
    jobs.sort()

    def name_of(tid):
        return sde.types[tid]["name"] if tid in sde.types else str(tid)

    mat_rows = {}
    for tid, (buy, start, end) in rows.items():
        name = name_of(tid)
        vol = Decimal(sde.volume(tid)) * buy if tid in sde.types else Decimal(0)
        prev = mat_rows.get(name, (0, Decimal(0), 0, 0))
        mat_rows[name] = (prev[0] + buy, prev[1] + vol, prev[2] + start, prev[3] + end)

    os.makedirs(args.output, exist_ok=True)
    with open(os.path.join(args.output, "materials.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        for name in sorted(mat_rows):
            qty, vol, start, end = mat_rows[name]
            w.writerow([name, qty, _fmt_decimal(vol), start, end])
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for name, r, c, d in jobs:
            w.writerow([name, r, _fmt_decimal(d), c])
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact typeName of a product or blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--material-efficiency", "-me", dest="material_efficiency",
                   type=_bounded_int(0, 10), default=0, metavar="ME",
                   help="Material efficiency, integer in [0,10] (default 0)")
    p.add_argument("--time-efficiency", "-te", dest="time_efficiency",
                   type=_bounded_int(0, 20, even=True), default=0, metavar="TE",
                   help="Time efficiency, even integer in [0,20] (default 0)")
    p.add_argument("--display-waste", "-waste", dest="display_waste", action="store_true",
                   help="Show material waste relative to ME 10")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering for a T2/T3 item")
    p.add_argument("name", help="Exact typeName of a Tech II/III product or its blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--skill", type=int, default=5, choices=range(1, 6), metavar="{1-5}",
                   help="Level for all relevant skills (default 5)")
    p = sub.add_parser("plan", help="Create a build plan (materials.csv, jobs.csv)")
    p.add_argument("build", help="Build string, e.g. 'Barrage L 10 10 20 x10'")
    p.add_argument("--config", required=True, help="YAML build config file")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--output", required=True, help="Output directory")
    p.add_argument("--build-all", dest="build_all", action="store_true",
                   help="Also build every buildable component in the tree")
    p.add_argument("--stocks", default=None,
                   help="File of '{Item Name} {Quantity}' lines currently on hand")
    p.add_argument("--targets", default=None,
                   help="File of '{Item Name} {Quantity}' stock levels to maintain")
    args = parser.parse_args(argv)
    if args.command == "plan":
        return cmd_plan(args)
    if args.command == "recipe":
        return cmd_recipe(args)
    if args.command == "invention":
        return cmd_invention(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
