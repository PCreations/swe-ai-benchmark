#!/usr/bin/env python3
"""EVE Online industry helper built on the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import math
import os
import sys
from decimal import Decimal, InvalidOperation
from fractions import Fraction

MANUFACTURING = 1
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
SHIP_CATEGORY = "Ship"


def _none(v):
    return None if v in (None, "", "None") else v


def read_csv(sde, name):
    path = os.path.join(sde, name)
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


def load_simple_yaml(path):
    """Load a flat `key: value` mapping (falls back to PyYAML if available)."""
    try:
        import yaml  # type: ignore

        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        pass
    result = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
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
        for r in read_csv(path, "invTypes.csv.bz2"):
            self.types[int(r["typeID"])] = r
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
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            mg = _none(r["metaGroupID"])
            if mg is not None:
                self.meta_types[int(r["typeID"])] = int(mg)

        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        # blueprint -> {activity: (product, qty)}; product -> [(bp, activity)]
        self.bp_products = {}
        self.product_bps = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            self.bp_products.setdefault(bp, {})[act] = (prod, qty)
            self.product_bps.setdefault(prod, []).append((bp, act))

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), int(r["quantity"]))
            )

        # Invention / reverse engineering data
        self.inv_sources = {}  # product bp -> [(source bp/relic, activity, runs)]
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            src, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            self.inv_sources.setdefault(prod, []).append((src, act, qty))
        self.inv_probability = {}
        for r in read_csv(path, "industryActivityProbabilities.csv.bz2"):
            act = int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act, int(r["productTypeID"]))
            self.inv_probability[key] = Fraction(r["probability"])
        self.inv_materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            self.inv_materials.setdefault((int(r["typeID"]), act), []).append(
                (int(r["materialTypeID"]), int(r["quantity"]))
            )
        self.inv_skills = {}
        for r in read_csv(path, "industryActivitySkills.csv.bz2"):
            act = int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            self.inv_skills.setdefault((int(r["typeID"]), act), []).append(
                (int(r["skillID"]), int(r["level"]))
            )

        vol_path = os.path.join(path, "ship_volumes.yaml")
        self.ship_volumes = load_simple_yaml(vol_path) if os.path.exists(vol_path) else {}

        self.by_name = {}
        for tid, r in self.types.items():
            if self.is_published(tid):
                self.by_name.setdefault(r["typeName"], []).append(tid)

    # ------------------------------------------------------------------
    def is_published(self, tid):
        r = self.types.get(tid)
        return r is not None and str(r.get("published", "0")).strip() in ("1", "True", "true")

    def name(self, tid):
        r = self.types.get(tid)
        return r["typeName"] if r else str(tid)

    def group_and_category(self, tid):
        g = self.groups.get(int(self.types[tid]["groupID"]))
        if g is None:
            return None, None
        c = self.categories.get(int(g["categoryID"]))
        return (c["categoryName"] if c else None), g["groupName"]

    def market_path(self, tid):
        mg = _none(self.types[tid].get("marketGroupID"))
        if mg is None:
            return None
        parts, seen = [], set()
        cur = int(mg)
        while cur is not None and cur in self.market_groups and cur not in seen:
            seen.add(cur)
            row = self.market_groups[cur]
            parts.append(row["marketGroupName"])
            parent = _none(row["parentGroupID"])
            cur = int(parent) if parent is not None else None
        return " > ".join(reversed(parts)) if parts else None

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg) if mg is not None else None
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, tid):
        cat, grp = self.group_and_category(tid)
        if cat == SHIP_CATEGORY and grp in self.ship_volumes:
            return Decimal(str(self.ship_volumes[grp])), True
        try:
            return Decimal(self.types[tid]["volume"]), False
        except (InvalidOperation, TypeError):
            return Decimal(0), False

    def is_buildable(self, tid):
        return any(self.is_published(bp) for bp, _ in self.product_bps.get(tid, ()))

    # ------------------------------------------------------------------
    def _bp_sort_key(self, entry):
        bp, act = entry
        return (0 if self.is_published(bp) else 1, BUILD_ACTIVITIES.index(act), bp)

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity) or None."""
        candidates = sorted(self.by_name.get(name, []))
        # Name is a blueprint/formula
        for tid in candidates:
            acts = self.bp_products.get(tid)
            if acts:
                for act in BUILD_ACTIVITIES:
                    if act in acts:
                        return acts[act][0], tid, act
        # Name is a product
        for tid in candidates:
            bps = self.product_bps.get(tid)
            if bps:
                bp, act = sorted(bps, key=self._bp_sort_key)[0]
                return tid, bp, act
        return None


def format_volume(vol, is_ship):
    if is_ship:
        return f"{vol:.2f}"
    s = format(vol.normalize(), "f")
    if "." not in s:
        s += ".0"
    return s


def render_table(rows, header=("Item", "Quantity", "Buildable")):
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i])
              for i in range(len(header))]
    lines = ["| " + " | ".join(h.ljust(w) for h, w in zip(header, widths)) + " |"]
    lines.append("|" + "|".join(":" + "-" * w + ":" for w in widths) + "|")
    for r in rows:
        lines.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    return lines


MAX_ME = 10


def me_amount(quantity, me, runs=1):
    """ceil(max(1, quantity * (1 - ME/100) * runs)) computed exactly."""
    return math.ceil(max(Fraction(1), Fraction(quantity) * Fraction(100 - me, 100) * runs))


def recipe_block(sde, name, me=0, te=0, display_waste=False):
    resolved = sde.resolve(name)
    if resolved is None:
        return None
    product, bp, act = resolved
    _, qty = sde.bp_products[bp][act]
    cat, grp = sde.group_and_category(product)
    market = sde.market_path(product)
    vol, is_ship = sde.volume(product)
    seconds = sde.activity_time.get((bp, act), 0)
    minutes = math.ceil(Fraction(seconds) * Fraction(100 - te, 100) / 60)

    mats = sde.materials.get((bp, act), [])
    rows = []
    for m, q in mats:
        if act == MANUFACTURING:
            amount = me_amount(q, me)
            waste = amount - me_amount(q, MAX_ME)
        else:  # ME does not apply to reactions
            amount, waste = q, 0
        buildable = "Yes" if sde.is_buildable(m) else "No"
        if display_waste:
            rows.append((sde.name(m), str(amount), str(waste), buildable))
        else:
            rows.append((sde.name(m), str(amount), buildable))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {cat} > {grp}",
        f"Market Group: {market if market is not None else 'None'}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {format_volume(vol, is_ship)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    if display_waste:
        lines.extend(render_table(rows, ("Item", "Quantity", "Waste", "Buildable")))
    else:
        lines.extend(render_table(rows))
    return "\n".join(lines)


# ----------------------------------------------------------------------
# Invention / reverse engineering
# ----------------------------------------------------------------------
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
# "None" first, then alphabetical (as in the reference examples).
DECRYPTORS.sort(key=lambda d: (d[0] != "None", d[0].lower()))

RELIC_QUALITIES = [
    ("Intact", Fraction("0.26"), 20),
    ("Malfunctioning", Fraction("0.21"), 10),
    ("Wrecked", Fraction("0.14"), 3),
]
BASE_ME, BASE_TE = 2, 4


def relic_quality(name):
    words = name.split()
    for idx, (q, chance, runs) in enumerate(RELIC_QUALITIES):
        if q in words:
            return idx, chance, runs
    return None


def resolve_invention(sde, name):
    """Return (product, T2/T3 blueprint) for an invention target, or None."""
    candidates = sorted(sde.by_name.get(name, []))

    def invented(bp):
        return any(sde.is_published(s) for s, _, _ in sde.inv_sources.get(bp, ()))

    for tid in candidates:
        acts = sde.bp_products.get(tid)
        if acts and MANUFACTURING in acts and invented(tid):
            return acts[MANUFACTURING][0], tid
    for tid in candidates:
        bps = [bp for bp, act in sde.product_bps.get(tid, ())
               if act == MANUFACTURING and invented(bp)]
        if bps:
            bps.sort(key=lambda b: (not sde.is_published(b), b))
            return tid, bps[0]
    return None


def format_probability(p):
    p = min(max(p, 0.0), 1.0)
    return f"{p * 100:.2f}"


def render_invention_table(header, rows, min_widths):
    widths = [max(m, len(h) + 1, *(len(r[i]) for r in rows))
              for i, (h, m) in enumerate(zip(header, min_widths))]
    lines = ["|" + "|".join(" " + h.ljust(w) for h, w in zip(header, widths)) + "|"]
    lines.append("|" + "|".join("-" * (w + 1) for w in widths) + "|")
    for r in rows:
        lines.append("|" + "|".join(" " + c.ljust(w) for c, w in zip(r, widths)) + "|")
    return lines


def invention_block(sde, name, skill):
    resolved = resolve_invention(sde, name)
    if resolved is None:
        return None
    product, bp = resolved
    tech = sde.tech_level(product)
    sources = sorted(
        (s for s in sde.inv_sources[bp] if sde.is_published(s[0])),
        key=lambda s: s[0],
    )
    is_t3 = tech == "Tech III" or any(relic_quality(sde.name(s)) for s, _, _ in sources)
    if is_t3:
        tech = "Tech III"
        relics = [s for s in sources if relic_quality(sde.name(s[0]))]
        relics.sort(key=lambda s: (relic_quality(sde.name(s[0]))[0],
                                   sde.name(s[0]).lower(), s[0]))
        sources = relics or sources
    else:
        tech = "Tech II"
    first_src, first_act, base_runs_t2 = sources[0]

    mats = sde.inv_materials.get((first_src, first_act), [])
    datacores = sorted((sde.name(m) for m, _ in mats), key=lambda n: (n.lower(), n))
    per_run = mats[0][1] if mats else 0
    skills = sde.inv_skills.get((first_src, first_act), [])
    skill_names = sorted((sde.name(s) for s, _ in skills), key=lambda n: (n.lower(), n))
    n_science = sum(1 for n in skill_names if "Encryption" not in n)
    n_encryption = len(skill_names) - n_science
    # Float evaluation, accumulating each skill's contribution in turn; this
    # reproduces the reference rounding of exact .xx5 ties (e.g. 44.63, 55.12).
    skill_factor = 1.0
    for _ in range(n_science):
        skill_factor += skill / 30
    for _ in range(n_encryption):
        skill_factor += skill / 40
    seconds = sde.activity_time.get((first_src, first_act), 0)
    minutes = math.ceil(seconds / 60)

    def decryptor_rows(base, base_runs, prefix=()):
        out = []
        for dname, mult, druns, dme, dte in DECRYPTORS:
            p = float(base) * skill_factor * (1 + mult / 100)
            out.append(prefix + (dname, format_probability(p), str(base_runs + druns),
                                 str(BASE_ME + dme), str(BASE_TE + dte)))
        return out

    cat, grp = sde.group_and_category(product)
    market = sde.market_path(product)
    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {cat} > {grp}",
        f"Market Group: {market if market is not None else 'None'}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {sde.name(first_src)} ({first_src})")
    lines += [
        f"Datacores: {', '.join(datacores)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]
    rows = []
    if is_t3:
        for src, _act, _runs in sources:
            rq = relic_quality(sde.name(src))
            _, base, base_runs = rq if rq else (None, Fraction(0), _runs)
            rows += decryptor_rows(base, base_runs, (sde.name(src),))
        header = ("Invented From", "Decryptor", "Probability", "Runs", "ME", "TE")
        lines += render_invention_table(header, rows, (29, 32, 12, 5, 3, 3))
    else:
        base = sde.inv_probability.get((first_src, first_act, bp), Fraction(0))
        rows = decryptor_rows(base, base_runs_t2)
        header = ("Decryptor", "Probability", "Runs", "ME", "TE")
        lines += render_invention_table(header, rows, (32, 12, 5, 3, 3))
    return "\n".join(lines)


# ----------------------------------------------------------------------
# Build planning
# ----------------------------------------------------------------------
DECRYPTOR_BY_NAME = {d[0]: d for d in DECRYPTORS}
SECONDS_PER_DAY = 86400


def skill_factor_for(sde, src, act, skill):
    skills = sde.inv_skills.get((src, act), [])
    names = [sde.name(s) for s, _ in skills]
    n_encryption = sum(1 for n in names if "Encryption" in n)
    factor = 1.0
    for _ in range(len(names) - n_encryption):
        factor += skill / 30
    for _ in range(n_encryption):
        factor += skill / 40
    return factor


def parse_build_string(sde, text):
    """Return a dict describing the build, or raise ValueError."""
    tokens = text.split()
    jobs = 1
    if tokens and len(tokens[-1]) > 1 and tokens[-1][0] in "xX" and tokens[-1][1:].isdigit():
        jobs = int(tokens[-1][1:])
        tokens = tokens[:-1]
    for i in range(len(tokens), 0, -1):
        name = " ".join(tokens[:i])
        if name not in sde.by_name:
            continue
        rest = tokens[i:]
        build = {"name": name, "jobs": jobs, "runs": 1, "me": 0, "te": 0,
                 "decryptor": None, "relic": None, "invention": False}
        if not rest:
            return build
        if not rest[0].isdigit():
            continue
        build["runs"] = int(rest[0])
        rest = rest[1:]
        if not rest:
            return build
        if len(rest) == 2 and all(t.lstrip("-").isdigit() for t in rest):
            build["me"], build["te"] = int(rest[0]), int(rest[1])
            return build
        # Invention / reverse engineering: decryptor name, optional relic name
        for j in range(len(rest), 0, -1):
            dname = " ".join(rest[:j])
            if dname in DECRYPTOR_BY_NAME:
                relic = " ".join(rest[j:])
                if relic and relic not in sde.by_name:
                    break
                build.update(invention=True, decryptor=dname, relic=relic or None)
                return build
    raise ValueError(f"cannot parse build string: {text!r}")


def plan_build(sde, build, te_bonus, skill):
    """Return (materials {type_id: qty}, jobs [(name, runs, days, count)])."""
    buy = {}

    def add(tid, qty):
        buy[tid] = buy.get(tid, 0) + qty

    runs, jobs = build["runs"], build["jobs"]
    me, te = build["me"], build["te"]
    if build["invention"]:
        resolved = resolve_invention(sde, build["name"])
        if resolved is None:
            raise ValueError(f"no inventable item named {build['name']!r}")
        product, bp = resolved
        act = MANUFACTURING
        sources = [s for s in sde.inv_sources[bp] if sde.is_published(s[0])]
        if build["relic"]:
            relic_ids = set(sde.by_name[build["relic"]])
            matches = [s for s in sources if s[0] in relic_ids]
            if not matches:
                raise ValueError(f"{build['relic']!r} cannot be used for {build['name']!r}")
            src, inv_act, base_runs = matches[0]
            rq = relic_quality(build["relic"])
            if rq:
                _, base, base_runs = rq
            else:
                base = sde.inv_probability.get((src, inv_act, bp), Fraction(0))
        else:
            sources = [s for s in sources if s[1] == INVENTION] or sources
            sources.sort(key=lambda s: s[0])
            src, inv_act, base_runs = sources[0]
            base = sde.inv_probability.get((src, inv_act, bp), Fraction(0))
        dname, mult, druns, dme, dte = DECRYPTOR_BY_NAME[build["decryptor"]]
        prob = float(base) * skill_factor_for(sde, src, inv_act, skill) * (1 + mult / 100)
        prob = min(max(prob, 0.0), 1.0)
        prob = Fraction(format_probability(prob)) / 100
        bp_runs = max(1, base_runs + druns)
        me, te = BASE_ME + dme, BASE_TE + dte
        bps_needed = math.ceil(Fraction(runs * jobs, bp_runs))
        attempts = math.ceil(bps_needed / prob) if prob > 0 else 0
        for m, q in sde.inv_materials.get((src, inv_act), []):
            add(m, q * attempts)
        if dname != "None":
            add(sde.by_name[dname][0], attempts)
        if build["relic"]:
            add(src, attempts)
    else:
        resolved = sde.resolve(build["name"])
        if resolved is None:
            raise ValueError(f"no buildable item named {build['name']!r}")
        product, bp, act = resolved

    for m, q in sde.materials.get((bp, act), []):
        # ME can never reduce a material below one unit per run.
        per_job = max(runs, me_amount(q, me, runs)) if act == MANUFACTURING else q * runs
        add(m, per_job * jobs)

    seconds = sde.activity_time.get((bp, act), 0)
    if act == MANUFACTURING:
        factor = Fraction(100 - te, 100) * Fraction(100 - te_bonus, 100)
    else:
        factor = Fraction(1)
    days = Fraction(seconds * runs) * factor / SECONDS_PER_DAY
    job_rows = [(sde.name(bp), runs, f"{float(days):.2f}", jobs)]
    return buy, job_rows


def write_plan(sde, buy, job_rows, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    mat_rows = []
    for tid, qty in buy.items():
        if qty <= 0:
            continue
        vol, _ = sde.volume(tid)
        mat_rows.append((sde.name(tid), qty, format_volume(vol * qty, False), 0, 0))
    mat_rows.sort(key=lambda r: r[0])
    with open(os.path.join(out_dir, "materials.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        w.writerows(mat_rows)
    job_rows = sorted(job_rows, key=lambda r: (r[0], r[1], r[3], float(r[2])))
    with open(os.path.join(out_dir, "jobs.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        w.writerows(job_rows)


def cmd_plan(args):
    if not os.path.isdir(args.sde):
        print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    try:
        config = load_simple_yaml(args.config)
    except OSError as exc:
        print(f"error: cannot read config: {exc}", file=sys.stderr)
        return 2
    te_bonus = int(float(config.get("te_bonus", 0) or 0))
    skill = int(float(config.get("invention_skill", 5) or 5))
    sde = SDE(args.sde)
    try:
        build = parse_build_string(sde, args.build)
        buy, job_rows = plan_build(sde, build, te_bonus, skill)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    write_plan(sde, buy, job_rows, args.output)
    return 0


def skill_level(value):
    try:
        level = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid skill level: {value!r}")
    if not 1 <= level <= 5:
        raise argparse.ArgumentTypeError("skill level must be between 1 and 5")
    return level


def material_efficiency(value):
    try:
        me = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid material efficiency: {value!r}")
    if not 0 <= me <= 10:
        raise argparse.ArgumentTypeError("material efficiency must be an integer in [0, 10]")
    return me


def time_efficiency(value):
    try:
        te = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid time efficiency: {value!r}")
    if not 0 <= te <= 20 or te % 2:
        raise argparse.ArgumentTypeError("time efficiency must be an even integer in [0, 20]")
    return te


def cmd_invention(args):
    if not os.path.isdir(args.sde):
        print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    block = invention_block(sde, args.name, args.skill)
    if block is None:
        print(f"error: no inventable item or blueprint named {args.name!r}", file=sys.stderr)
        return 1
    print(block)
    return 0


def cmd_recipe(args):
    if not os.path.isdir(args.sde):
        print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    block = recipe_block(sde, args.name, args.material_efficiency,
                         args.time_efficiency, args.display_waste)
    if block is None:
        print(f"error: no buildable item or blueprint named {args.name!r}", file=sys.stderr)
        return 1
    print(block)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact typeName of a product or blueprint")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--material-efficiency", "-me", type=material_efficiency, default=0,
                   help="Material efficiency 0-10 (default 0)")
    p.add_argument("--time-efficiency", "-te", type=time_efficiency, default=0,
                   help="Time efficiency, even integer 0-20 (default 0)")
    p.add_argument("--display-waste", "-waste", action="store_true",
                   help="Show material waste relative to ME 10")
    p.set_defaults(func=cmd_recipe)
    p = sub.add_parser("invention", help="Plan invention / reverse engineering jobs")
    p.add_argument("name", help="Exact typeName of a Tech II/III product or blueprint")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--skill", type=skill_level, default=5, help="Skill level 1-5 (default 5)")
    p.set_defaults(func=cmd_invention)
    p = sub.add_parser("plan", help="Create a build plan (materials.csv, jobs.csv)")
    p.add_argument("build", help="Build string, e.g. 'Barrage L 10 None x10'")
    p.add_argument("--config", required=True, help="YAML build config file")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--output", required=True, help="Output directory")
    p.set_defaults(func=cmd_plan)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
