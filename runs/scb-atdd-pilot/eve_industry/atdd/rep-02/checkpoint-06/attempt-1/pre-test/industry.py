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


# --- build planning ---------------------------------------------------------

class BuildSpec:
    def __init__(self, name, runs=1, jobs=1, me=0, te=0, decryptor=None, relic=None,
                 invention=False):
        self.name, self.runs, self.jobs = name, runs, jobs
        self.me, self.te = me, te
        self.decryptor, self.relic, self.invention = decryptor, relic, invention


def _is_int(tok):
    return tok.isdigit()


def parse_build_string(text, sde):
    """Parse a build string into a BuildSpec (see `plan` command help)."""
    tokens = text.split()
    if not tokens:
        raise ValueError("empty build string")
    jobs = 1
    if len(tokens) > 1 and tokens[-1][:1] in ("x", "X") and _is_int(tokens[-1][1:]):
        jobs = int(tokens[-1][1:])
        tokens = tokens[:-1]
    if jobs < 1:
        raise ValueError("number of jobs must be at least 1")
    known = sde.name_to_id

    # Invention / reverse engineering: ... {runs} {decryptor} [{relic}]
    for dname in sorted(DECRYPTORS, key=len, reverse=True):
        dtoks = dname.split()
        n = len(dtoks)
        for i in range(1, len(tokens) - n):
            if tokens[i:i + n] != dtoks or not _is_int(tokens[i - 1]):
                continue
            item = " ".join(tokens[:i - 1])
            rest = " ".join(tokens[i + n:])
            if item not in known or (rest and rest not in known):
                continue
            return BuildSpec(item, int(tokens[i - 1]), jobs, decryptor=dname,
                             relic=rest or None, invention=True)
        if len(tokens) > n + 1 and tokens[-n:] == dtoks and _is_int(tokens[-n - 1]):
            item = " ".join(tokens[:-n - 1])
            return BuildSpec(item, int(tokens[-n - 1]), jobs, decryptor=dname,
                             invention=True)

    # Normal: {name} {runs} {ME} {TE}
    if len(tokens) >= 4 and all(_is_int(t) for t in tokens[-3:]):
        item = " ".join(tokens[:-3])
        if item in known or " ".join(tokens) not in known:
            runs, me, te = (int(t) for t in tokens[-3:])
            return BuildSpec(item, runs, jobs, me=me, te=te)

    # Item: {name} [{runs}]
    if len(tokens) >= 2 and _is_int(tokens[-1]) and " ".join(tokens) not in known:
        return BuildSpec(" ".join(tokens[:-1]), int(tokens[-1]), jobs)
    return BuildSpec(" ".join(tokens), 1, jobs)


def load_config(path):
    import yaml  # type: ignore

    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    te_bonus = int(data.get("te_bonus", 0))
    skill = int(data.get("invention_skill", 5))
    if not 0 <= te_bonus <= 30:
        raise ValueError("te_bonus must be between 0 and 30")
    if not 1 <= skill <= 5:
        raise ValueError("invention_skill must be between 1 and 5")
    split_days = float(data.get("split_days", 3.0))
    if not 0 < split_days <= 30:
        raise ValueError("split_days must be greater than 0 and at most 30")
    comp = data.get("component_bpo_defaults") or {}
    if not isinstance(comp, dict):
        raise ValueError("component_bpo_defaults must be a mapping")
    comp_me = int(comp.get("me", 10))
    comp_te = int(comp.get("te", 20))
    if not 0 <= comp_me <= 10:
        raise ValueError("component_bpo_defaults.me must be between 0 and 10")
    if not 0 <= comp_te <= 20:
        raise ValueError("component_bpo_defaults.te must be between 0 and 20")
    return {"te_bonus": te_bonus, "invention_skill": skill, "split_days": split_days,
            "component_me": comp_me, "component_te": comp_te}


def plan_material_amount(qty, me, runs):
    """Materials for one job: never less than one unit per run."""
    return max(runs, math.ceil(Fraction(qty) * (1 - Fraction(me, 100)) * runs))


def blueprints_needed(runs, jobs, bp_runs):
    """Invented blueprints needed for `jobs` jobs of `runs` runs each."""
    if bp_runs <= 0:
        raise ValueError("invented blueprint has no runs")
    if runs <= bp_runs:
        return math.ceil(jobs / (bp_runs // runs))
    return jobs * math.ceil(runs / bp_runs)


def invention_source(sde, bp, relic_name=None):
    sources = sde.inv_outputs.get(bp, [])
    if relic_name is not None:
        sources = [s for s in sources if sde.type_name(s[0]) == relic_name]
        if not sources:
            raise LookupError(f"{relic_name!r} cannot reverse engineer {sde.type_name(bp)!r}")
    if not sources:
        raise LookupError(f"{sde.type_name(bp)!r} cannot be invented or reverse engineered")
    sources = sorted(sources, key=lambda x: (relic_rank(sde.type_name(x[0])),
                                             sde.type_name(x[0]).lower(), x[0]))
    return sources[0]


CAPITAL_GROUPS = {
    "Capital Industrial Ship", "Carrier", "Dreadnought", "Lancer Dreadnought",
    "Force Auxiliary", "Freighter", "Jump Freighter", "Supercarrier", "Titan",
}
SECONDS_PER_DAY = 86400


def product_blueprint(sde, prod):
    """Pick the blueprint used to build a product: manufacturing first."""
    options = sde.product_bps.get(prod, [])
    bps = sorted(bp for bp, act in options if act == MANUFACTURING)
    if not bps:
        bps = sorted(bp for bp, _ in options)
    if not bps:
        return None
    bp = bps[0]
    act = next(a for b, a in options if b == bp)
    qty = next((q for a, p, q in sde.bp_products[bp] if a == act and p == prod), 1)
    return bp, act, qty


def run_seconds(sde, bp, act, te, te_bonus):
    """Exact real seconds for one run after blueprint TE and the TE bonus."""
    return Fraction(sde.activity_time.get((bp, act), 0)) \
        * (1 - Fraction(te, 100)) * (1 - Fraction(te_bonus, 100))


def job_days(per_run_seconds, runs):
    return round(float(per_run_seconds * runs / SECONDS_PER_DAY), 2)


def split_runs(total_runs, per_run_seconds, split_days):
    """Split `total_runs` into [(runs, count)] so no job reaches the limit.

    A job is split once its duration reaches min(30, split_days) days; each
    resulting job stays strictly below that limit and all differ by at most
    one run. Single-run jobs are never split.
    """
    limit = Fraction(min(30.0, split_days)) * SECONDS_PER_DAY
    n = total_runs
    if n <= 1 or per_run_seconds <= 0 or per_run_seconds * n < limit:
        return [(n, 1)]
    # Largest number of runs whose duration stays strictly below the limit.
    max_runs = max(1, math.ceil(limit / per_run_seconds) - 1)
    t = math.ceil(n / max_runs)
    b, x = divmod(n, t)
    if b + 1 == max_runs and x > t / 2 and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = divmod(n, t)
    out = []
    if x:
        out.append((b + 1, x))
    if t - x:
        out.append((b, t - x))
    return out


def is_t1_capital(sde, prod):
    cat, group = sde.group_line(prod)
    return cat == SHIP_CATEGORY and group in CAPITAL_GROUPS \
        and sde.tech_level(prod) == "Tech I"


def build_plan(sde, spec, config, build_all=False):
    prod = sde.resolve_product(spec.name)
    bps = sorted(bp for bp, act in sde.product_bps.get(prod, []) if act == MANUFACTURING)
    if not bps:
        bps = sorted(bp for bp, _ in sde.product_bps.get(prod, []))
    if not bps:
        raise LookupError(f"No manufacturing or reaction recipe for {spec.name!r}")
    if spec.invention:
        bp = next((b for b in bps if sde.inv_outputs.get(b)), None)
        if bp is None:
            raise LookupError(f"{spec.name!r} cannot be invented or reverse engineered")
    else:
        bp = bps[0]
    act = next(a for b, a in sde.product_bps[prod] if b == bp)
    te_bonus = config["te_bonus"]
    split_days = config.get("split_days", 3.0)

    purchases = {}
    demand = {}  # buildable intermediate products -> quantity required

    def buy(tid, qty):
        purchases[tid] = purchases.get(tid, 0) + qty

    def need(tid, qty):
        if build_all and sde.buildable(tid):
            demand[tid] = demand.get(tid, 0) + qty
        else:
            buy(tid, qty)

    me, te = spec.me, spec.te
    if spec.invention:
        src, src_act, sde_runs = invention_source(sde, bp, spec.relic)
        mult, d_runs, d_me, d_te = DECRYPTORS[spec.decryptor]
        baseline = relic_baseline(sde.type_name(src)) if src_act == REVERSE_ENGINEERING \
            else None
        if baseline is None:
            baseline = (sde.inv_prob.get((src, src_act, bp), 0.0), sde_runs)
        skill_names = {sde.type_name(s) for s in sde.inv_skills.get((src, src_act), [])}
        n_science = sum(1 for n in skill_names if "Encryption Methods" not in n)
        chance = success_chance(baseline[0], n_science, config["invention_skill"], mult)
        if chance <= 0:
            raise ValueError("invention success chance is zero")
        bp_runs = baseline[1] + d_runs
        attempts = math.ceil(blueprints_needed(spec.runs, spec.jobs, bp_runs) / chance)
        for mid, q in sde.inv_materials.get((src, src_act), []):
            buy(mid, q * attempts)
        if spec.decryptor != "None":
            buy(sde.name_to_id[spec.decryptor], attempts)
        me, te = BASE_ME + d_me, BASE_TE + d_te

    if act != MANUFACTURING:
        me = 0
    per_run = run_seconds(sde, bp, act, te, te_bonus)
    pieces = split_runs(spec.runs, per_run, split_days) if build_all else [(spec.runs, 1)]
    jobs = []
    for runs, count in pieces:
        total = count * spec.jobs
        for mid, q in sde.materials.get((bp, act), []):
            need(mid, plan_material_amount(q, me, runs) * total)
        jobs.append((sde.type_name(bp), runs, job_days(per_run, runs), total))

    leftovers = {}
    if build_all:
        jobs.extend(_build_components(sde, config, demand, buy, leftovers))

    materials = []
    for tid, qty in purchases.items():
        volume = float(sde.volume(tid) * qty) if tid in sde.types else 0.0
        materials.append((sde.type_name(tid), qty, volume, 0, 0))
    for tid, extra in leftovers.items():
        if extra > 0 and tid not in purchases:
            materials.append((sde.type_name(tid), 0, 0.0, 0, extra))
    materials.sort(key=lambda r: r[0])
    jobs.sort(key=lambda j: (j[0], j[1], j[3], j[2]))
    return materials, jobs


def _build_components(sde, config, demand, buy, leftovers):
    """Plan jobs for every buildable item in `demand`, recursively.

    Items are processed in topological order (all consumers first) so each
    item's total requirement is known before its runs are decided.
    """
    recipes = {}
    children = {}
    stack = list(demand)
    while stack:
        tid = stack.pop()
        if tid in recipes:
            continue
        recipe = product_blueprint(sde, tid)
        recipes[tid] = recipe
        bp, act, _ = recipe
        kids = {m for m, _ in sde.materials.get((bp, act), []) if sde.buildable(m)}
        children[tid] = kids
        stack.extend(kids)
    indegree = {tid: 0 for tid in recipes}
    for kids in children.values():
        for k in kids:
            indegree[k] += 1
    ready = sorted(t for t, d in indegree.items() if d == 0)
    jobs = []
    order = 0
    while ready:
        tid = ready.pop(0)
        order += 1
        bp, act, out_qty = recipes[tid]
        required = demand.get(tid, 0)
        if required > 0 and out_qty > 0:
            if act == MANUFACTURING:
                if is_t1_capital(sde, tid):
                    me, te = 0, 0
                else:
                    me, te = config.get("component_me", 10), config.get("component_te", 20)
            else:
                me, te = 0, 0
            total_runs = math.ceil(required / out_qty)
            per_run = run_seconds(sde, bp, act, te, config["te_bonus"])
            for runs, count in split_runs(total_runs, per_run, config.get("split_days", 3.0)):
                for mid, q in sde.materials.get((bp, act), []):
                    qty = plan_material_amount(q, me, runs) * count
                    if mid in recipes:
                        demand[mid] = demand.get(mid, 0) + qty
                    else:
                        buy(mid, qty)
                jobs.append((sde.type_name(bp), runs, job_days(per_run, runs), count))
            leftovers[tid] = total_runs * out_qty - required
        for k in sorted(children[tid]):
            indegree[k] -= 1
            if indegree[k] == 0:
                ready.append(k)
    if order != len(recipes):
        raise ValueError("circular dependency in build tree")
    return jobs


def write_plan(outdir, materials, jobs):
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "materials.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        w.writerows(materials)
    with open(os.path.join(outdir, "jobs.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        w.writerows((n, r, repr(round(float(d), 2)), c) for n, r, d, c in jobs)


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
    pp = sub.add_parser("plan", help="Create a build plan (materials.csv, jobs.csv)")
    pp.add_argument("build", help="Build string, e.g. 'Barrage L 10 None x10'")
    pp.add_argument("--config", required=True, help="YAML build config file")
    pp.add_argument("--sde", required=True, help="Path to the SDE directory")
    pp.add_argument("--output", required=True, help="Output directory for the CSV files")
    pp.add_argument("--build-all", dest="build_all", action="store_true",
                    help="Also build every buildable component in the tree")
    args = parser.parse_args(argv)

    if args.command == "plan":
        try:
            config = load_config(args.config)
            sde = SDE(args.sde)
            spec = parse_build_string(args.build, sde)
            materials, jobs = build_plan(sde, spec, config, build_all=args.build_all)
            write_plan(args.output, materials, jobs)
        except (LookupError, FileNotFoundError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return 0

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
