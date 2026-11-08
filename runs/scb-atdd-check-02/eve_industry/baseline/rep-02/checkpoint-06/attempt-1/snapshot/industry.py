#!/usr/bin/env python3
"""EVE Online industry helper: recipe reports from the Static Data Export."""
import argparse
import bz2
import csv
import math
import os
import sys
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction

MANUFACTURING = 1
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
SHIP_CATEGORY_NAME = "Ship"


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
    volumes = {}
    if not os.path.exists(path):
        return volumes
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            key = key.strip().strip("'\"")
            val = val.strip().strip("'\"")
            if not val:
                continue
            try:
                volumes[key] = Decimal(val)
            except InvalidOperation:
                continue
    return volumes


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}  # published only
        self.all_types = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = int(r["typeID"])
            self.all_types[tid] = r
            if r.get("published") == "1":
                self.types[tid] = r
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
            mg = to_int(r.get("metaGroupID"))
            if mg is not None:
                self.meta_types[int(r["typeID"])] = mg

        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(int(r["typeID"]), int(r["activityID"]))] = to_int(r["time"]) or 0

        self.bp_products = {}  # (bpID, activity) -> (productID, qty)
        self.product_bps = {}  # productID -> [(bpID, activity)]
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod = int(r["typeID"]), int(r["productTypeID"])
            if bp not in self.types or prod not in self.types:
                continue
            qty = to_int(r["quantity"]) or 0
            self.bp_products.setdefault((bp, act), (prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))

        self.materials = {}  # (bpID, activity) -> [(matID, qty)]
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), to_int(r["quantity"]) or 0)
            )

        self.ship_volumes = load_ship_volumes(path)

        self.name_index = {}
        for tid in sorted(self.types):
            self.name_index.setdefault(self.types[tid]["typeName"], []).append(tid)

    def recipe_for_product(self, prod):
        cands = self.product_bps.get(prod, [])
        if not cands:
            return None
        return sorted(cands, key=lambda c: (0 if c[1] == MANUFACTURING else 1, c[0]))[0]

    def recipe_for_blueprint(self, bp):
        for act in BUILD_ACTIVITIES:
            if (bp, act) in self.bp_products:
                return (bp, act)
        return None

    def is_buildable(self, tid):
        return tid in self.product_bps

    def resolve(self, name):
        ids = self.name_index.get(name)
        if not ids:
            return None
        for tid in ids:
            rec = self.recipe_for_blueprint(tid)
            if rec:
                return self.bp_products[rec][0], rec
        for tid in ids:
            rec = self.recipe_for_product(tid)
            if rec:
                return tid, rec
        return ids[0], None

    def type_name(self, tid):
        r = self.all_types.get(tid)
        return r["typeName"] if r else str(tid)

    def group_line(self, tid):
        g = self.groups.get(to_int(self.all_types[tid]["groupID"]))
        if not g:
            return "Unknown > Unknown"
        c = self.categories.get(to_int(g["categoryID"]))
        cname = c["categoryName"] if c else "Unknown"
        return f"{cname} > {g['groupName']}"

    def market_path(self, tid):
        mg = to_int(self.all_types[tid].get("marketGroupID"))
        parts, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            parts.append(row["marketGroupName"])
            mg = to_int(row.get("parentGroupID"))
        return " > ".join(reversed(parts)) if parts else "None"

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg) if mg is not None else None
        return name if name in ("Tech I", "Tech II", "Tech III") else "Tech I"

    def is_ship(self, tid):
        g = self.groups.get(to_int(self.all_types[tid]["groupID"]))
        if not g:
            return False
        c = self.categories.get(to_int(g["categoryID"]))
        return bool(c and c["categoryName"] == SHIP_CATEGORY_NAME)

    def volume(self, tid):
        r = self.all_types[tid]
        if self.is_ship(tid):
            g = self.groups.get(to_int(r["groupID"]))
            if g and g["groupName"] in self.ship_volumes:
                return self.ship_volumes[g["groupName"]]
        try:
            return Decimal(r["volume"])
        except (InvalidOperation, TypeError):
            return Decimal(0)


def format_volume(v):
    """Trailing zeros stripped, but at least two decimals (15000.00, 0.025, 0.01)."""
    s = format(Decimal(v), "f")
    if "." in s:
        s = s.rstrip("0")
    whole, _, frac = s.partition(".")
    return f"{whole}.{frac.ljust(2, '0')}"


def cmd_recipe(args):
    if not 0 <= args.material_efficiency <= 10:
        print("Error: --material-efficiency must be an integer between 0 and 10", file=sys.stderr)
        return 1
    if not 0 <= args.time_efficiency <= 20 or args.time_efficiency % 2:
        print("Error: --time-efficiency must be an even integer between 0 and 20", file=sys.stderr)
        return 1
    sde = SDE(args.sde)
    res = sde.resolve(args.name)
    if res is None:
        print(f"Error: unknown item '{args.name}'", file=sys.stderr)
        return 1
    prod, rec = res
    if rec is None:
        print(f"Error: no manufacturing or reaction recipe for '{args.name}'", file=sys.stderr)
        return 1
    _, act = rec
    _, out_qty = sde.bp_products[rec]
    me, te = args.material_efficiency, args.time_efficiency
    seconds = Fraction(sde.activity_time.get(rec, 0)) * (1 - Fraction(te, 100))
    minutes = math.ceil(seconds / 60)

    def amount(qty, eff, runs=1):
        if act != MANUFACTURING:
            eff = 0
        return math.ceil(max(1, qty * (1 - Fraction(eff, 100)) * runs))

    lines = [
        f"ITEM: {sde.type_name(prod)} ({prod})",
        f"Group: {sde.group_line(prod)}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {format_volume(sde.volume(prod))}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {out_qty}",
        f"Run Time: {minutes}",
    ]
    if args.display_waste:
        lines += ["| Item | Quantity | Waste | Buildable |", "|:-:|:---:|:---:|---:|"]
    else:
        lines += ["| Item | Quantity | Buildable |", "|:-:|:---:|---:|"]
    mats = sorted(
        ((sde.type_name(m), q, m) for m, q in sde.materials.get(rec, [])),
        key=lambda x: (x[0].lower(), x[0], x[2]),
    )
    for name, qty, mid in mats:
        need = amount(qty, me)
        build = "Yes" if sde.is_buildable(mid) else "No"
        if args.display_waste:
            waste = need - amount(qty, 10)
            lines.append(f"| {name} | {need} | {waste} | {build} |")
        else:
            lines.append(f"| {name} | {need} | {build} |")
    print("\n".join(lines))
    return 0

INVENTION = 8
REVERSE_ENGINEERING = 7
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)

DECRYPTORS = [
    # name, probability multiplier (%), runs, ME, TE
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
RELIC_BASELINES = [
    ("Intact", Fraction(26, 100), 20),
    ("Malfunctioning", Fraction(21, 100), 10),
    ("Wrecked", Fraction(14, 100), 3),
]
BASE_ME, BASE_TE = 2, 4


def to_fraction(value):
    try:
        return Fraction(Decimal(str(value).strip()))
    except (InvalidOperation, ValueError, TypeError):
        return Fraction(0)


def format_percent(p):
    d = Decimal(p.numerator * 100) / Decimal(p.denominator)
    return str(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def load_invention(sde):
    """Return (products, probs, mats, skills) for activities 7/8."""
    products = {}  # (srcID, act) -> {productBP: qty}
    for r in read_csv(sde.path, "industryActivityProducts.csv.bz2"):
        act = int(r["activityID"])
        if act in INVENTION_ACTIVITIES:
            key = (int(r["typeID"]), act)
            products.setdefault(key, {})[int(r["productTypeID"])] = to_int(r["quantity"]) or 0
    probs = {}
    for r in read_csv(sde.path, "industryActivityProbabilities.csv.bz2"):
        act = int(r["activityID"])
        if act in INVENTION_ACTIVITIES:
            probs[(int(r["typeID"]), act, int(r["productTypeID"]))] = to_fraction(r["probability"])
    mats = {}
    for r in read_csv(sde.path, "industryActivityMaterials.csv.bz2"):
        act = int(r["activityID"])
        if act in INVENTION_ACTIVITIES:
            mats.setdefault((int(r["typeID"]), act), []).append(
                (int(r["materialTypeID"]), to_int(r["quantity"]) or 0))
    skills = {}
    for r in read_csv(sde.path, "industryActivitySkills.csv.bz2"):
        act = int(r["activityID"])
        if act in INVENTION_ACTIVITIES:
            skills.setdefault((int(r["typeID"]), act), []).append(
                (int(r["skillID"]), to_int(r["level"]) or 0))
    return products, probs, mats, skills


def find_product_and_bp(sde, name):
    """Resolve a name to (product typeID, T2/T3 blueprint typeID)."""
    ids = sde.name_index.get(name)
    if not ids:
        return None
    for tid in ids:
        if (tid, MANUFACTURING) in sde.bp_products:
            return sde.bp_products[(tid, MANUFACTURING)][0], tid
    for tid in ids:
        bps = sorted(bp for bp, act in sde.product_bps.get(tid, []) if act == MANUFACTURING)
        if bps:
            return tid, bps[0]
    return None


def relic_rank(name):
    for i, (prefix, _, _) in enumerate(RELIC_BASELINES):
        if name.startswith(prefix):
            return i
    return len(RELIC_BASELINES)


def cmd_invention(args):
    if not 1 <= args.skill <= 5:
        print("Error: --skill must be between 1 and 5", file=sys.stderr)
        return 1
    sde = SDE(args.sde)
    res = find_product_and_bp(sde, args.name)
    if res is None:
        print(f"Error: unknown item or no blueprint for '{args.name}'", file=sys.stderr)
        return 1
    prod, bp = res
    products, probs, mats, skills = load_invention(sde)
    sources = sorted(
        (src, act) for (src, act), outs in products.items()
        if bp in outs and src in sde.types
    )
    if not sources:
        sources = sorted((src, act) for (src, act), outs in products.items() if bp in outs)
    if not sources:
        print(f"Error: '{args.name}' cannot be invented", file=sys.stderr)
        return 1

    tech = sde.tech_level(prod)
    is_t3 = tech == "Tech III" or (tech != "Tech II" and any(
        relic_rank(sde.type_name(s)) < len(RELIC_BASELINES) for s, _ in sources))
    tech = "Tech III" if is_t3 else "Tech II"
    if is_t3:
        relic_sources = [s for s in sources if relic_rank(sde.type_name(s[0])) < len(RELIC_BASELINES)]
        if relic_sources:
            sources = relic_sources
        sources.sort(key=lambda s: (relic_rank(sde.type_name(s[0])), sde.type_name(s[0]).lower(), s[0]))
    else:
        sources = sources[:1]

    first = sources[0]
    dc = {}
    for m, q in mats.get(first, []):
        dc[m] = q
    datacore_names = sorted({sde.type_name(m) for m in dc}, key=lambda n: (n.lower(), n))
    per_run = max(dc.values()) if dc else 0
    skill_rows = skills.get(first, [])
    skill_names = sorted({sde.type_name(s) for s, _ in skill_rows}, key=lambda n: (n.lower(), n))
    minutes = math.ceil(sde.activity_time.get(first, 0) / 60)

    lvl = args.skill
    # Float arithmetic, accumulating each skill's term in turn, matches the
    # reference rounding of the published examples.
    sci_skills = [s for s, _ in skill_rows if "Encryption" not in sde.type_name(s)]
    enc_skills = [s for s, _ in skill_rows if "Encryption" in sde.type_name(s)]
    skill_mult = 1.0
    for _ in sci_skills:
        skill_mult += lvl / 30
    for _ in enc_skills:
        skill_mult += lvl / 40

    def row_values(base, base_runs, dec):
        dname, pm, dr, dme, dte = dec
        p = float(base) * skill_mult * (1 + pm / 100)
        p = min(max(p, 0.0), 1.0)
        return [dname, f"{p * 100:.2f}", str(base_runs + dr), str(BASE_ME + dme), str(BASE_TE + dte)]

    lines = [
        f"ITEM: {sde.type_name(prod)} ({prod})",
        f"Group: {sde.group_line(prod)}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {sde.type_name(first[0])} ({first[0]})")
    lines += [
        f"Datacores: {', '.join(datacore_names)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]

    def fmt(cells, widths):
        return "|" + "".join(" " + c.ljust(w) + "|" for c, w in zip(cells, widths))

    if is_t3:
        widths = [29, 32, 12, 5, 3, 3]
        lines.append(fmt(["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"], widths))
        lines.append("|" + "|".join("-" * (w + 1) for w in widths) + "|")
        for src in sources:
            sname = sde.type_name(src[0])
            rank = relic_rank(sname)
            if rank < len(RELIC_BASELINES):
                _, base, base_runs = RELIC_BASELINES[rank]
            else:
                base = probs.get((src[0], src[1], bp), Fraction(0))
                base_runs = products[src].get(bp, 1)
            for dec in DECRYPTORS:
                lines.append(fmt([sname] + row_values(base, base_runs, dec), widths))
    else:
        widths = [32, 12, 5, 3, 3]
        lines.append(fmt(["Decryptor", "Probability", "Runs", "ME", "TE"], widths))
        lines.append("|" + "|".join("-" * (w + 1) for w in widths) + "|")
        base = probs.get((first[0], first[1], bp), Fraction(0))
        base_runs = products[first].get(bp, 1)
        for dec in DECRYPTORS:
            lines.append(fmt(row_values(base, base_runs, dec), widths))
    print("\n".join(lines))
    return 0


def load_config(path):
    cfg = {}
    try:
        import yaml
        with open(path, encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh) or {}
    except ImportError:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.split("#", 1)[0].strip()
                if ":" in line:
                    k, _, v = line.partition(":")
                    cfg[k.strip()] = v.strip()
    return cfg


def is_int(tok):
    try:
        int(tok)
        return True
    except ValueError:
        return False


def parse_build_string(text, sde):
    """Return dict(name, runs, jobs, me, te, decryptor, relic, invention)."""
    tokens = text.split()
    jobs = 1
    if tokens and len(tokens[-1]) > 1 and tokens[-1][0] in "xX" and is_int(tokens[-1][1:]):
        jobs = int(tokens[-1][1:])
        tokens = tokens[:-1]
    if not tokens:
        raise ValueError("empty build string")
    # Invention / reverse engineering: <name> <runs> <decryptor|None> [relic]
    dec_names = sorted((d[0] for d in DECRYPTORS), key=lambda n: -len(n.split()))
    for i in range(2, len(tokens)):
        if not is_int(tokens[i - 1]):
            continue
        for dname in dec_names:
            dt = dname.split()
            if [t.lower() for t in tokens[i:i + len(dt)]] == [t.lower() for t in dt]:
                name = " ".join(tokens[:i - 1])
                relic = " ".join(tokens[i + len(dt):]) or None
                dec = next(d for d in DECRYPTORS if d[0] == dname)
                return dict(name=name, runs=int(tokens[i - 1]), jobs=jobs, me=0, te=0,
                            decryptor=dec, relic=relic, invention=True)
    full = " ".join(tokens)
    if len(tokens) >= 4 and all(is_int(t) for t in tokens[-3:]):
        name = " ".join(tokens[:-3])
        if name in sde.name_index or full not in sde.name_index:
            return dict(name=name, runs=int(tokens[-3]), jobs=jobs, me=int(tokens[-2]),
                        te=int(tokens[-1]), decryptor=None, relic=None, invention=False)
    if len(tokens) >= 2 and is_int(tokens[-1]):
        name = " ".join(tokens[:-1])
        if name in sde.name_index or full not in sde.name_index:
            return dict(name=name, runs=int(tokens[-1]), jobs=jobs, me=0, te=0,
                        decryptor=None, relic=None, invention=False)
    return dict(name=full, runs=1, jobs=jobs, me=0, te=0, decryptor=None, relic=None,
                invention=False)


def invention_skill_mult(sde, skill_rows, lvl):
    mult = 1.0
    for s, _ in skill_rows:
        if "Encryption" not in sde.type_name(s):
            mult += lvl / 30
    for s, _ in skill_rows:
        if "Encryption" in sde.type_name(s):
            mult += lvl / 40
    return mult


def plan_invention(sde, bp, dec, relic, skill):
    """Return (probability, max_runs, me, te, materials per attempt)."""
    products, probs, mats, skills = load_invention(sde)
    sources = sorted((src, act) for (src, act), outs in products.items()
                     if bp in outs and src in sde.types)
    if not sources:
        sources = sorted((src, act) for (src, act), outs in products.items() if bp in outs)
    if not sources:
        raise ValueError("item cannot be invented")
    src = sources[0]
    base = None
    base_runs = None
    if relic:
        match = [s for s in sources if sde.type_name(s[0]).lower() == relic.lower()]
        if not match:
            match = [s for s in sources if relic.lower() in sde.type_name(s[0]).lower()]
        if match:
            src = match[0]
        rank = relic_rank(sde.type_name(src[0]) if match else relic)
        if rank < len(RELIC_BASELINES):
            _, base, base_runs = RELIC_BASELINES[rank]
    if base is None:
        base = probs.get((src[0], src[1], bp), Fraction(0))
        base_runs = products[src].get(bp, 1)
    _, pm, dr, dme, dte = dec
    p = float(base) * invention_skill_mult(sde, skills.get(src, []), skill) * (1 + pm / 100)
    p = min(max(p, 0.0), 1.0)
    return p, base_runs + dr, BASE_ME + dme, BASE_TE + dte, mats.get(src, [])


def format_buy_volume(v):
    d = Decimal(v).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    s = format(d, "f").rstrip("0")
    if s.endswith("."):
        s += "0"
    return s


CAPITAL_GROUPS = {"Carrier", "Dreadnought", "Lancer Dreadnought", "Force Auxiliary",
                  "Supercarrier", "Titan", "Capital Industrial Ship", "Freighter",
                  "Jump Freighter"}


def is_t1_capital(sde, tid):
    if not sde.is_ship(tid) or sde.tech_level(tid) != "Tech I":
        return False
    g = sde.groups.get(to_int(sde.all_types[tid]["groupID"]))
    return bool(g and g["groupName"] in CAPITAL_GROUPS)


def run_seconds(sde, rec, te, te_bonus):
    return (Fraction(sde.activity_time.get(rec, 0)) * (1 - Fraction(te, 100))
            * (1 - Fraction(te_bonus, 100)))


def job_days(sde, rec, runs, te, te_bonus):
    seconds = run_seconds(sde, rec, te, te_bonus) * runs
    days = Decimal(seconds.numerator) / Decimal(seconds.denominator) / Decimal(86400)
    return days.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def split_runs(sde, rec, n, te, te_bonus, split_days):
    """Split n runs into [(runs, count)] so no job reaches the day limit."""
    limit = min(Fraction(30), split_days)
    dpr = run_seconds(sde, rec, te, te_bonus) / 86400
    if n <= 1 or dpr <= 0 or n * dpr < limit:
        return [(n, 1)]
    max_runs = max(1, math.ceil(limit / dpr) - 1)
    t = math.ceil(n / max_runs)
    b, x = divmod(n, t)
    if b + 1 == max_runs and x > t / 2 and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = divmod(n, t)
    out = []
    if x:
        out.append((b + 1, x))
    if t - x and b > 0:
        out.append((b, t - x))
    return out


def build_order(sde, roots):
    """Buildable items reachable from roots, each after all its consumers."""
    order, state = [], {}

    def visit(tid):
        stack = [(tid, iter(children(tid)))]
        state[tid] = 1
        while stack:
            node, it = stack[-1]
            for c in it:
                if c not in state:
                    state[c] = 1
                    stack.append((c, iter(children(c))))
                    break
            else:
                stack.pop()
                state[node] = 2
                order.append(node)

    def children(tid):
        rec = sde.recipe_for_product(tid)
        if rec is None:
            return []
        return [m for m, _ in sde.materials.get(rec, []) if sde.is_buildable(m)]

    for r in roots:
        if sde.is_buildable(r) and r not in state:
            visit(r)
    return list(reversed(order))


def cmd_plan(args):
    cfg = load_config(args.config) if args.config else {}
    te_bonus = int(cfg.get("te_bonus", 0) or 0)
    skill = int(cfg.get("invention_skill", 5) or 5)
    try:
        split_days = Fraction(Decimal(str(cfg.get("split_days", 3) if cfg.get("split_days") is not None else 3)))
        comp = cfg.get("component_bpo_defaults") or {}
        if not isinstance(comp, dict):
            comp = {}
        comp_me = int(comp.get("me", 10) if comp.get("me") is not None else 10)
        comp_te = int(comp.get("te", 20) if comp.get("te") is not None else 20)
    except (InvalidOperation, ValueError, TypeError):
        print("Error: invalid config", file=sys.stderr)
        return 1
    if split_days <= 0 or split_days > 30 or not 0 <= comp_me <= 10 or not 0 <= comp_te <= 20:
        print("Error: invalid config values", file=sys.stderr)
        return 1
    sde = SDE(args.sde)
    try:
        b = parse_build_string(args.build, sde)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    res = find_product_and_bp(sde, b["name"])
    if res is None:
        res2 = sde.resolve(b["name"])
        if res2 is None or res2[1] is None:
            print(f"Error: unknown item or no recipe for '{b['name']}'", file=sys.stderr)
            return 1
        prod, rec = res2
    else:
        prod, bp = res
        rec = (bp, MANUFACTURING)
    bp, act = rec
    runs, jobs = b["runs"], b["jobs"]
    me, te = b["me"], b["te"]
    try:
        stocks = parse_stock_file(args.stocks, sde) if args.stocks else {}
        targets = parse_stock_file(args.targets, sde) if args.targets else {}
    except (OSError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    consumed, produced = {}, {}

    def add(mid, qty):
        consumed[mid] = consumed.get(mid, 0) + qty

    if b["invention"]:
        try:
            p, max_runs, me, te, inv_mats = plan_invention(sde, bp, b["decryptor"], b["relic"], skill)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        total_runs = runs * jobs
        bps_needed = math.ceil(total_runs / max_runs) if max_runs > 0 else 0
        attempts = math.ceil(bps_needed / p - 1e-9) if p > 0 else 0
        for mid, q in inv_mats:
            add(mid, q * attempts)
        if b["decryptor"][0] != "None":
            ids = sde.name_index.get(b["decryptor"][0])
            if ids:
                add(ids[0], attempts)

    if act != MANUFACTURING:
        me = 0
    job_rows = {}  # (name, runs, days) -> count

    def add_jobs(bp_id, rec_, n_runs, count, me_, te_):
        for mid, q in sde.materials.get(rec_, []):
            per_job = math.ceil(max(n_runs, q * n_runs * (1 - Fraction(me_, 100))))
            add(mid, per_job * count)
        key = (sde.type_name(bp_id), n_runs, job_days(sde, rec_, n_runs, te_, te_bonus))
        job_rows[key] = job_rows.get(key, 0) + count

    if jobs > 0 and runs > 0:
        if args.build_all:
            for n_runs, count in split_runs(sde, rec, runs, te, te_bonus, split_days):
                add_jobs(bp, rec, n_runs, count * jobs, me, te)
        else:
            add_jobs(bp, rec, runs, jobs, me, te)

    def required(item):
        return consumed.get(item, 0) + targets.get(item, 0)

    target_build = [t for t in targets if sde.is_buildable(t)]
    if args.build_all:
        order = build_order(sde, list(consumed) + target_build)
    else:
        order = [t for t in build_order(sde, target_build) if t in targets]
    processed = set()
    for item in order:
        net = required(item) - stocks.get(item, 0)
        processed.add(item)
        if net <= 0:
            continue
        crec = sde.recipe_for_product(item)
        cbp, cact = crec
        out_qty = sde.bp_products[crec][1] or 1
        inv = None
        if item in targets and cact == MANUFACTURING:
            inv = target_invention(sde, cbp, skill)
        if inv is not None:
            p, max_runs, cme, cte, inv_mats = inv
            n_total = math.ceil(net / out_qty)
            bps_needed = math.ceil(n_total / max_runs) if max_runs > 0 else 0
            attempts = math.ceil(bps_needed / p - 1e-9) if p > 0 else 0
            for mid, q in inv_mats:
                add(mid, q * attempts)
        else:
            n_total = math.ceil(net / out_qty)
            if cact != MANUFACTURING or is_t1_capital(sde, item):
                cme, cte = 0, 0
            else:
                cme, cte = comp_me, comp_te
        produced[item] = produced.get(item, 0) + n_total * out_qty
        for n_runs, count in split_runs(sde, crec, n_total, cte, te_bonus, split_days):
            add_jobs(cbp, crec, n_runs, count, cme, cte)

    os.makedirs(args.output, exist_ok=True)
    rows = []
    for m in set(consumed) | set(produced) | set(targets):
        start_amt = stocks.get(m, 0)
        bought = 0
        if m not in processed:
            bought = max(0, required(m) - start_amt)
        made = produced.get(m, 0)
        used = consumed.get(m, 0)
        end_amt = start_amt + made + bought - used
        touched = used > 0 or made > 0
        if bought > 0 or ((end_amt > 0 or start_amt > 0) and touched):
            rows.append((sde.type_name(m), bought, start_amt, end_amt, m))
    rows.sort(key=lambda r: r[0])
    with open(os.path.join(args.output, "materials.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        for name, q, s, e, m in rows:
            w.writerow([name, q, format_buy_volume(sde.volume(m) * q), s, e])
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for (name, n_runs, days), count in sorted(job_rows.items()):
            dtxt = format_buy_volume(days) if args.build_all else f"{days:.2f}"
            w.writerow([name, n_runs, dtxt, count])
    return 0


_INVENTABLE_CACHE = {}


def target_invention(sde, bp, skill):
    """Invention parameters (no decryptor) if bp is inventable, else None."""
    if bp not in _INVENTABLE_CACHE:
        products = load_invention(sde)[0]
        _INVENTABLE_CACHE.clear()
        for outs in products.values():
            for o in outs:
                _INVENTABLE_CACHE[o] = True
        if bp not in _INVENTABLE_CACHE:
            _INVENTABLE_CACHE[bp] = False
    if not _INVENTABLE_CACHE.get(bp):
        return None
    try:
        return plan_invention(sde, bp, DECRYPTORS[0], None, skill)
    except ValueError:
        return None


def parse_quantity(tok):
    tok = tok.replace(",", "").replace("_", "")
    if not tok or not (tok.isdigit() or (tok[0] in "+-" and tok[1:].isdigit())):
        return None
    return int(tok)


def stock_type_id(sde, name):
    ids = sde.name_index.get(name)
    if not ids:
        lname = name.lower()
        for n, i in sde.name_index.items():
            if n.lower() == lname:
                ids = i
                break
    if not ids:
        return None
    for tid in ids:
        if sde.is_buildable(tid):
            return tid
    return ids[0]


def parse_stock_file(path, sde):
    """Parse '{Item Name} {Quantity} [anything]' lines into {typeID: qty}."""
    out = {}
    with open(path, encoding="utf-8-sig") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            tokens = line.split()
            best = None
            first = None
            for i in range(1, len(tokens)):
                qty = parse_quantity(tokens[i])
                if qty is None:
                    continue
                name = " ".join(tokens[:i])
                if first is None:
                    first = (name, qty)
                tid = stock_type_id(sde, name)
                if tid is not None:
                    best = (tid, qty)
            if best is None:
                if first is None:
                    raise ValueError(f"invalid stock line: '{line}'")
                raise ValueError(f"unknown item '{first[0]}'")
            tid, qty = best
            out[tid] = out.get(tid, 0) + qty
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", nargs="+")
    p.add_argument("--sde", required=True)
    p.add_argument("--material-efficiency", "-me", type=int, default=0)
    p.add_argument("--time-efficiency", "-te", type=int, default=0)
    p.add_argument("--display-waste", "-waste", action="store_true")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", nargs="+")
    p.add_argument("--sde", required=True)
    p.add_argument("--skill", type=int, default=5)
    p = sub.add_parser("plan", help="Create a build plan")
    p.add_argument("build", nargs="+")
    p.add_argument("--config")
    p.add_argument("--sde", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--build-all", action="store_true")
    p.add_argument("--stocks")
    p.add_argument("--targets")
    args = parser.parse_args(argv)
    if args.command == "plan":
        args.build = " ".join(args.build)
        return cmd_plan(args)
    if args.command == "invention":
        args.name = " ".join(args.name)
        return cmd_invention(args)
    if args.command == "recipe":
        args.name = " ".join(args.name)
        return cmd_recipe(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
