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


# ----------------------------------------------------------------- plan ----
SECONDS_PER_DAY = 86400
DECRYPTOR_BY_NAME = {d[0]: d for d in DECRYPTORS}


def _is_int(tok):
    return tok.isdigit()


def parse_build_string(sde, text):
    """Parse a build string into a dict describing the build."""
    tokens = text.split()
    count = 1
    if tokens and len(tokens[-1]) > 1 and tokens[-1][0] in "xX" and _is_int(tokens[-1][1:]):
        count = int(tokens.pop()[1:])
    if not tokens:
        raise SDEError("empty build string")
    build = {"count": count, "decryptor": None, "relic": None, "invention": False}

    # Normal form: {name} {runs} {ME} {TE}
    if len(tokens) >= 4 and all(_is_int(t) for t in tokens[-3:]):
        name = " ".join(tokens[:-3])
        if name in sde.names:
            build.update(name=name, runs=int(tokens[-3]),
                         me=int(tokens[-2]), te=int(tokens[-1]))
            return build

    # Invention / reverse engineering: {name} {runs} {decryptor|None} [{relic}]
    for i in range(1, len(tokens)):
        if not _is_int(tokens[i]):
            continue
        name = " ".join(tokens[:i])
        if name not in sde.names:
            continue
        rest = " ".join(tokens[i + 1:])
        if not rest:
            continue
        for dec in DECRYPTORS:
            dname = dec[0]
            if rest == dname:
                relic = None
            elif rest.startswith(dname + " ") and rest[len(dname) + 1:] in sde.names:
                relic = rest[len(dname) + 1:]
            else:
                continue
            build.update(name=name, runs=int(tokens[i]), invention=True,
                         decryptor=dec, relic=relic)
            return build

    # Item form: {name} [{runs}]
    runs = 1
    if len(tokens) >= 2 and _is_int(tokens[-1]):
        runs = int(tokens.pop())
    build.update(name=" ".join(tokens), runs=runs, me=0, te=0)
    return build


def invention_plan(sde, product, bp, build, skill):
    """Return (me, te, consumed materials dict) for the invention part of a build."""
    sources_map, probs, mats_map, skills_map = sde.invention_data()
    sources = sources_map.get(bp)
    if not sources:
        raise SDEError("%r cannot be invented or reverse engineered" % build["name"])
    relic = build["relic"]
    if relic is not None:
        rid = sde.names[relic]
        matches = [s for s in sources if s[0] == rid]
        if not matches:
            raise SDEError("%r cannot be reverse engineered from %r" % (build["name"], relic))
        src, act, base_runs = matches[0]
        rank = relic_rank(relic)
        if rank < len(RELIC_BASELINES):
            _, base, base_runs = RELIC_BASELINES[rank]
        else:
            base = probs.get((src, act, bp), Fraction(0))
    else:
        cands = [s for s in sources if relic_rank(sde.type_name(s[0])) == len(RELIC_BASELINES)]
        if not cands:
            raise SDEError("%r requires a relic for reverse engineering" % build["name"])
        src, act, base_runs = sorted(cands, key=lambda s: (s[1] != INVENTION, s[0]))[0]
        base = probs.get((src, act, bp), Fraction(0))

    dname, mult, druns, dme, dte = build["decryptor"]
    skill_names = [sde.type_name(s) for s in set(skills_map.get((src, act), []))]
    science_count = len([n for n in skill_names if "Encryption Methods" not in n])
    p = success_chance(base, science_count, skill, mult)
    if p <= 0:
        raise SDEError("invention success chance is zero for %r" % build["name"])

    max_runs = base_runs + druns
    total_runs = build["runs"] * build["count"]
    blueprints = math.ceil(Fraction(total_runs, max_runs))
    attempts = math.ceil(blueprints / p - 1e-12)

    consumed = {}
    for mid, qty in mats_map.get((src, act), []):
        consumed[mid] = consumed.get(mid, 0) + qty * attempts
    if dname != "None":
        did = sde.names.get(dname)
        if did is None:
            raise SDEError("unknown decryptor: %r" % dname)
        consumed[did] = consumed.get(did, 0) + attempts
    if relic is not None:
        consumed[src] = consumed.get(src, 0) + attempts
    return BASE_ME + dme, BASE_TE + dte, consumed


def format_buy_volume(amount, raw_volume):
    try:
        vol = Decimal(str(raw_volume))
    except InvalidOperation:
        vol = Decimal(0)
    text = format((vol * amount).normalize(), "f")
    if "." not in text:
        text += ".0"
    return text


def format_days(seconds):
    days = (Decimal(seconds.numerator) / Decimal(seconds.denominator)) / SECONDS_PER_DAY
    rounded = days.quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")
    return str(float(rounded))


def load_config(path):
    import yaml

    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except OSError as exc:
        raise SDEError("cannot read config %s: %s" % (path, exc))
    if not isinstance(data, dict):
        raise SDEError("config must be a mapping")
    te_bonus = int(data.get("te_bonus", 0))
    skill = int(data.get("invention_skill", 5))
    if not 0 <= te_bonus <= 30:
        raise SDEError("te_bonus must be an integer in [0,30]")
    if not 1 <= skill <= 5:
        raise SDEError("invention_skill must be an integer in [1,5]")
    try:
        split_days = float(data.get("split_days", 3.0))
    except (TypeError, ValueError):
        raise SDEError("split_days must be a number <= 30")
    if not 0 < split_days <= 30:
        raise SDEError("split_days must be a number in (0,30]")
    defaults = data.get("component_bpo_defaults") or {}
    if not isinstance(defaults, dict):
        raise SDEError("component_bpo_defaults must be a mapping")
    try:
        comp_me = int(defaults.get("me", 10))
        comp_te = int(defaults.get("te", 20))
    except (TypeError, ValueError):
        raise SDEError("component_bpo_defaults me/te must be integers")
    if not 0 <= comp_me <= MAX_ME:
        raise SDEError("component_bpo_defaults.me must be an integer in [0,10]")
    if not 0 <= comp_te <= 20:
        raise SDEError("component_bpo_defaults.te must be an integer in [0,20]")
    return {"te_bonus": te_bonus, "invention_skill": skill, "split_days": split_days,
            "component_me": comp_me, "component_te": comp_te}


CAPITAL_SHIP_GROUPS = {
    "Capital Industrial Ship", "Carrier", "Dreadnought", "Lancer Dreadnought",
    "Force Auxiliary", "Freighter", "Jump Freighter", "Supercarrier", "Titan",
}


def is_t1_capital(sde, tid):
    cat, group = sde.category_of(tid), sde.group_of(tid)
    return (cat is not None and cat["categoryName"] == SHIP_CATEGORY and group is not None
            and group["groupName"] in CAPITAL_SHIP_GROUPS
            and sde.meta.get(tid) in (None, "Tech I"))


def split_runs(n, days_per_run, split_days):
    """Split a job of ``n`` runs into [(runs, count)] so none reaches the threshold."""
    threshold = Fraction(min(30, Fraction(str(split_days))))
    if n <= 1 or days_per_run <= 0 or n * days_per_run < threshold:
        return [(n, 1)]
    # largest number of runs whose total time stays strictly below the threshold
    max_runs = max(1, math.ceil(threshold / days_per_run) - 1)
    t = math.ceil(Fraction(n, max_runs))
    b, x = n // t, n % t
    if b + 1 == max_runs and x > Fraction(t, 2) and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = n // t, n % t
    jobs = []
    if x:
        jobs.append((b + 1, x))
    if t - x:
        jobs.append((b, t - x))
    return jobs


def job_materials(sde, bp, act, runs, me):
    """Materials consumed by a single job of ``runs`` runs."""
    mats = {}
    for mid, qty in sde.materials.get((bp, act), []):
        mats[mid] = mats.get(mid, 0) + qty
    result = {}
    for mid, qty in mats.items():
        if act == MANUFACTURING:
            result[mid] = math.ceil(max(Fraction(runs), qty * (1 - Fraction(me, 100)) * runs))
        else:
            result[mid] = qty * runs
    return result


def job_seconds(sde, bp, act, runs, te, te_bonus):
    te = te if act == MANUFACTURING else 0
    return Fraction(sde.activity_time.get((bp, act), 0) * runs
                    * (1 - Fraction(te, 100)) * (1 - Fraction(te_bonus, 100)))


def parse_stock_file(sde, path):
    """Parse ``{Item Name} {Quantity} ...anything`` lines into {typeID: qty}."""
    if path is None:
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        raise SDEError("cannot read %s: %s" % (path, exc))
    lower = {}
    for name, tid in sde.names.items():
        lower.setdefault(name.lower(), tid)
    result = {}
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        tokens = line.split()
        found = None
        for i in range(1, len(tokens)):
            qty_tok = tokens[i].replace(",", "")
            if not _is_int(qty_tok):
                continue
            name = " ".join(tokens[:i])
            tid = sde.names.get(name)
            if tid is None:
                tid = lower.get(name.lower())
            if tid is not None:
                found = (tid, int(qty_tok))
                break
        if found is None:
            raise SDEError("%s:%d: expected '{Item Name} {Quantity}', got %r"
                           % (path, lineno, line))
        tid, qty = found
        if qty < 0:
            raise SDEError("%s:%d: quantity must not be negative" % (path, lineno))
        result[tid] = result.get(tid, 0) + qty
    return result


def is_inventable(sde, bp):
    return bool(sde.invention_data()[0].get(bp))


def target_invention(sde, bp, runs, skill):
    """Invention (no decryptor) needed for ``runs`` runs of an inventable blueprint."""
    sources = sde.invention_data()[0].get(bp, [])
    relic = None
    if not [s for s in sources if relic_rank(sde.type_name(s[0])) == len(RELIC_BASELINES)]:
        relics = sorted(sources, key=lambda s: (relic_rank(sde.type_name(s[0])), s[0]))
        relic = sde.type_name(relics[0][0])
    build = {"name": sde.type_name(bp), "relic": relic, "decryptor": DECRYPTORS[0],
             "runs": runs, "count": 1}
    return invention_plan(sde, None, bp, build, skill)


def build_plan(sde, build_string, config, build_all=False, stocks=None, targets=None):
    """Return (materials rows, jobs rows) for a build string."""
    stocks = stocks or {}
    targets = targets or {}
    build = parse_build_string(sde, build_string)
    product, bp, act = sde.resolve(build["name"])
    runs, count = build["runs"], build["count"]
    if runs < 1 or count < 1:
        raise SDEError("runs and job count must be positive")

    demand = {}  # typeID -> total quantity consumed by the plan

    def consume(mats):
        for mid, qty in mats.items():
            demand[mid] = demand.get(mid, 0) + qty

    if build["invention"]:
        me, te, consumed = invention_plan(sde, product, bp, build, config["invention_skill"])
        consume(consumed)
    else:
        me, te = build["me"], build["te"]
        if not 0 <= me <= MAX_ME:
            raise SDEError("material efficiency must be an integer in [0,10]")
        if not 0 <= te <= 20 or te % 2:
            raise SDEError("time efficiency must be an even integer in [0,20]")

    te_bonus = config["te_bonus"]
    split_days = config["split_days"]
    jobs = {}  # (blueprint name, runs) -> [seconds, count]

    def add_jobs(bp_id, activity, total_jobs, job_me, job_te):
        """Schedule jobs; add their materials to ``demand``."""
        for job_runs, job_count in total_jobs:
            consume({mid: qty * job_count for mid, qty in
                     job_materials(sde, bp_id, activity, job_runs, job_me).items()})
            key = (sde.type_name(bp_id), job_runs)
            secs = job_seconds(sde, bp_id, activity, job_runs, job_te, te_bonus)
            entry = jobs.setdefault(key, [secs, 0])
            entry[1] += job_count

    if not build_all:
        add_jobs(bp, act, [(runs, count)], me, te)
    else:
        per_run_days = job_seconds(sde, bp, act, 1, te, te_bonus) / SECONDS_PER_DAY
        top_jobs = [(r, c * count) for r, c in split_runs(runs, per_run_days, split_days)]
        add_jobs(bp, act, top_jobs, me, te)

    recipes = {}

    def recipe_for(tid):
        if tid not in recipes:
            _, rbp, ract = sde.resolve(sde.type_name(tid)) if sde.is_buildable(tid) \
                else (None, None, None)
            recipes[tid] = (rbp, ract)
        return recipes[tid]

    # topological order of buildable components (consumers before producers)
    order, state = [], {}

    def visit(tid):
        if state.get(tid) == 2:
            return
        if state.get(tid) == 1:
            raise SDEError("cyclic recipe involving %r" % sde.type_name(tid))
        state[tid] = 1
        rbp, ract = recipe_for(tid)
        for mid, _ in sde.materials.get((rbp, ract), []):
            if sde.is_buildable(mid):
                visit(mid)
        state[tid] = 2
        order.append(tid)

    for mid in list(demand) + sorted(targets):
        if sde.is_buildable(mid):
            visit(mid)
    order.reverse()

    # Components are built when --build-all is given; stock targets always are.
    produced = {}
    for tid in order:
        if not (build_all or tid in targets):
            continue
        need = demand.get(tid, 0) + targets.get(tid, 0) - stocks.get(tid, 0)
        if need <= 0:
            continue
        rbp, ract = recipe_for(tid)
        out_qty = sde.bp_products[(rbp, ract)][1]
        n = math.ceil(Fraction(need, out_qty))
        produced[tid] = n * out_qty
        if tid in targets and ract == MANUFACTURING and is_inventable(sde, rbp):
            cme, cte, consumed = target_invention(sde, rbp, n, config["invention_skill"])
            consume(consumed)
        elif ract == MANUFACTURING and not is_t1_capital(sde, tid):
            cme, cte = config["component_me"], config["component_te"]
        else:  # reactions have no ME/TE; T1 capitals use ME=0/TE=0
            cme, cte = 0, 0
        dpr = job_seconds(sde, rbp, ract, 1, cte, te_bonus) / SECONDS_PER_DAY
        add_jobs(rbp, ract, split_runs(n, dpr, split_days), cme, cte)

    material_rows = []
    for mid in set(demand) | set(produced) | set(targets):
        used = demand.get(mid, 0)
        start = stocks.get(mid, 0)
        buy = 0 if mid in produced else max(0, used + targets.get(mid, 0) - start)
        end = start + produced.get(mid, 0) + buy - used
        if mid not in demand and mid not in produced and buy == 0:
            continue  # untouched stock / already satisfied target
        if buy == 0 and start == 0 and end == 0:
            continue  # intermediate fully consumed by the plan
        vol = sde.types[mid]["volume"] if mid in sde.types else 0
        material_rows.append((sde.type_name(mid), str(buy), format_buy_volume(buy, vol),
                              str(start), str(end)))
    material_rows.sort(key=lambda r: r[0])

    job_rows = [(name, r, format_days(secs), c) for (name, r), (secs, c) in jobs.items()]
    job_rows.sort(key=lambda r: (r[0], r[1], r[3], float(r[2])))
    return material_rows, [(n, str(r), d, str(c)) for n, r, d, c in job_rows]


def write_plan(output_dir, material_rows, job_rows):
    os.makedirs(output_dir, exist_ok=True)
    with open(os.path.join(output_dir, "materials.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        w.writerows(material_rows)
    with open(os.path.join(output_dir, "jobs.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        w.writerows(job_rows)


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
    pp = sub.add_parser("plan", help="create a build plan for an item")
    pp.add_argument("build", help="build string")
    pp.add_argument("--config", required=True, help="YAML build config file")
    pp.add_argument("--sde", required=True, help="path to the SDE directory")
    pp.add_argument("--output", required=True, help="output directory")
    pp.add_argument("--build-all", dest="build_all", action="store_true",
                    help="build every buildable component in the tree")
    pp.add_argument("--stocks", default=None, help="file of items currently on hand")
    pp.add_argument("--targets", default=None, help="file of stock levels to maintain")
    args = parser.parse_args(argv)

    try:
        sde = SDE(args.sde)
        if args.command == "recipe":
            print(recipe_block(sde, args.name, args.me, args.te, args.waste))
        elif args.command == "invention":
            print(invention_block(sde, args.name, args.skill))
        elif args.command == "plan":
            config = load_config(args.config)
            stocks = parse_stock_file(sde, args.stocks)
            targets = parse_stock_file(sde, args.targets)
            materials, jobs = build_plan(sde, args.build, config, args.build_all,
                                         stocks, targets)
            write_plan(args.output, materials, jobs)
    except SDEError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
