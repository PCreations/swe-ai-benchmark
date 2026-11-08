#!/usr/bin/env python3
"""EVE Online industry recipe planner using the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import math
import os
import sys
from fractions import Fraction
from decimal import Decimal, InvalidOperation

MANUFACTURING = 1
REACTIONS = 11
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)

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
RELIC_BASELINES = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]
BASE_ME = 2
BASE_TE = 4
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {1: "Tech I", 2: "Tech II", 14: "Tech III"}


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
    if v is None:
        return default
    v = v.strip()
    if v == "" or v == "None":
        return default
    try:
        return int(v)
    except ValueError:
        try:
            return int(float(v))
        except ValueError:
            return default


def to_decimal(v):
    if v is None:
        return Decimal(0)
    v = v.strip()
    if v in ("", "None"):
        return Decimal(0)
    try:
        return Decimal(v)
    except InvalidOperation:
        return Decimal(0)


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        for k, v in data.items():
            result[str(k)] = Decimal(str(v))
        return result
    except ImportError:
        pass
    with open(path, "r", encoding="utf-8") as fh:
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


def format_volume(vol):
    """At least two decimals; keep more if significant."""
    d = Decimal(vol)
    s = format(d.normalize(), "f") if d != 0 else "0"
    if "." in s:
        intpart, frac = s.split(".")
        frac = frac.rstrip("0")
    else:
        intpart, frac = s, ""
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{intpart}.{frac}"


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_ids = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(r.get("typeID"))
            if tid is None:
                continue
            t = {
                "typeID": tid,
                "groupID": to_int(r.get("groupID")),
                "typeName": r.get("typeName", ""),
                "volume": to_decimal(r.get("volume")),
                "published": to_int(r.get("published"), 0),
                "marketGroupID": to_int(r.get("marketGroupID")),
            }
            self.types[tid] = t
            self.name_to_ids.setdefault(t["typeName"], []).append(tid)

        self.groups = {}
        for r in read_csv(path, "invGroups.csv.bz2"):
            gid = to_int(r.get("groupID"))
            self.groups[gid] = {
                "categoryID": to_int(r.get("categoryID")),
                "groupName": r.get("groupName", ""),
            }
        self.categories = {}
        for r in read_csv(path, "invCategories.csv.bz2"):
            self.categories[to_int(r.get("categoryID"))] = r.get("categoryName", "")
        self.market_groups = {}
        for r in read_csv(path, "invMarketGroups.csv.bz2"):
            self.market_groups[to_int(r.get("marketGroupID"))] = (
                to_int(r.get("parentGroupID")),
                r.get("marketGroupName", ""),
            )
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta_types[to_int(r.get("typeID"))] = to_int(r.get("metaGroupID"))
        self.meta_groups = {}
        for r in read_csv(path, "invMetaGroups.csv.bz2"):
            self.meta_groups[to_int(r.get("metaGroupID"))] = r.get("metaGroupName", "")

        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            key = (to_int(r.get("typeID")), to_int(r.get("activityID")))
            self.activity_time[key] = to_int(r.get("time"), 0)

        # (blueprintID, activityID) -> list of (productID, qty)
        self.products = {}
        # productID -> list of (blueprintID, activityID)
        self.producers = {}
        # inventedBlueprintID -> list of (sourceID, activityID, runs)
        self.inventors = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            bp = to_int(r.get("typeID"))
            act = to_int(r.get("activityID"))
            pid = to_int(r.get("productTypeID"))
            qty = to_int(r.get("quantity"), 0)
            self.products.setdefault((bp, act), []).append((pid, qty))
            if act in (MANUFACTURING, REACTIONS):
                self.producers.setdefault(pid, []).append((bp, act))
            elif act in INVENTION_ACTIVITIES:
                self.inventors.setdefault(pid, []).append((bp, act, qty))

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            key = (to_int(r.get("typeID")), to_int(r.get("activityID")))
            self.materials.setdefault(key, []).append(
                (to_int(r.get("materialTypeID")), to_int(r.get("quantity"), 0))
            )

        self.probabilities = {}
        for r in read_csv(path, "industryActivityProbabilities.csv.bz2"):
            key = (to_int(r.get("typeID")), to_int(r.get("activityID")),
                   to_int(r.get("productTypeID")))
            try:
                self.probabilities[key] = float(r.get("probability"))
            except (TypeError, ValueError):
                continue

        self.skills = {}
        for r in read_csv(path, "industryActivitySkills.csv.bz2"):
            key = (to_int(r.get("typeID")), to_int(r.get("activityID")))
            self.skills.setdefault(key, []).append(
                (to_int(r.get("skillID")), to_int(r.get("level"), 0))
            )

        self.ship_volumes = load_ship_volumes(path)

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"] == 1)

    def find_type(self, name):
        ids = self.name_to_ids.get(name, [])
        published = [i for i in ids if self.is_published(i)]
        return sorted(published)

    def valid_producers(self, pid):
        out = []
        for bp, act in self.producers.get(pid, []):
            if not self.is_published(bp):
                continue
            out.append((bp, act))
        out.sort(key=lambda x: (x[1] != MANUFACTURING, x[0]))
        return out

    def is_buildable(self, tid):
        return bool(self.valid_producers(tid))

    def blueprint_recipe(self, bp):
        for act in (MANUFACTURING, REACTIONS):
            prods = self.products.get((bp, act))
            if prods:
                prods = sorted(prods, key=lambda p: (not self.is_published(p[0]), p[0]))
                return act, prods[0]
        return None

    def resolve(self, name):
        """Return (productID, blueprintID, activityID, quantity) or None."""
        candidates = self.find_type(name)
        # Prefer interpreting as blueprint if it has a recipe.
        for tid in candidates:
            rec = self.blueprint_recipe(tid)
            if rec:
                act, (pid, qty) = rec
                return pid, tid, act, qty
        for tid in candidates:
            prods = self.valid_producers(tid)
            if prods:
                bp, act = prods[0]
                qty = 0
                for p, q in self.products.get((bp, act), []):
                    if p == tid:
                        qty = q
                        break
                return tid, bp, act, qty
        return None

    def market_path(self, mgid):
        parts = []
        seen = set()
        while mgid is not None and mgid in self.market_groups and mgid not in seen:
            seen.add(mgid)
            parent, name = self.market_groups[mgid]
            parts.append(name)
            mgid = parent
        if not parts:
            return "None"
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        if mg in TECH_LEVELS:
            return TECH_LEVELS[mg]
        name = self.meta_groups.get(mg)
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, tid):
        t = self.types[tid]
        group = self.groups.get(t["groupID"], {})
        cat = self.categories.get(group.get("categoryID"), "")
        if cat == "Ship":
            gname = group.get("groupName", "")
            if gname in self.ship_volumes:
                return self.ship_volumes[gname]
        return t["volume"]


def cmd_recipe(args):
    sde = SDE(args.sde)
    name = " ".join(args.name) if isinstance(args.name, list) else args.name
    res = sde.resolve(name)
    if res is None:
        print(f"Error: no recipe found for '{name}'", file=sys.stderr)
        return 1
    pid, bp, act, qty = res
    t = sde.types.get(pid)
    if t is None:
        print(f"Error: unknown product type {pid}", file=sys.stderr)
        return 1
    group = sde.groups.get(t["groupID"], {})
    cat_name = sde.categories.get(group.get("categoryID"), "")
    me = getattr(args, "material_efficiency", 0) or 0
    te = getattr(args, "time_efficiency", 0) or 0
    show_waste = bool(getattr(args, "display_waste", False))
    if act != MANUFACTURING:
        me = te = 0
    run_seconds = sde.activity_time.get((bp, act), 0)
    run_seconds = Fraction(run_seconds) * Fraction(100 - te, 100)
    run_minutes = math.ceil(run_seconds / 60)

    mats = []
    for mid, mq in sde.materials.get((bp, act), []):
        mt = sde.types.get(mid)
        mname = mt["typeName"] if mt else str(mid)
        if act == MANUFACTURING:
            amount = material_amount(mq, me)
            waste = amount - material_amount(mq, 10)
        else:
            amount = mq
            waste = 0
        mats.append((mname, amount, waste, "Yes" if sde.is_buildable(mid) else "No"))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))

    lines = [
        f"ITEM: {t['typeName']} ({pid})",
        f"Group: {cat_name} > {group.get('groupName', '')}",
        f"Market Group: {sde.market_path(t['marketGroupID'])}",
        f"Tech Level: {sde.tech_level(pid)}",
        f"Volume: {format_volume(sde.volume(pid))}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {run_minutes}",
    ]
    if show_waste:
        lines += ["| Item | Quantity | Waste | Buildable |", "|:-:|:---:|:---:|---:|"]
        for mname, mq, w, b in mats:
            lines.append(f"| {mname} | {mq} | {w} | {b} |")
    else:
        lines += ["| Item | Quantity | Buildable |", "|:-:|:---:|---:|"]
        for mname, mq, w, b in mats:
            lines.append(f"| {mname} | {mq} | {b} |")
    print("\n".join(lines))
    return 0


def material_amount(per_run, me, runs=1):
    """ceil(max(1, per_run * (1 - ME/100) * runs)) using exact arithmetic."""
    if per_run <= 0:
        return 0
    val = Fraction(per_run) * Fraction(100 - me, 100) * runs
    return math.ceil(max(Fraction(1), val))


def type_name(sde, tid):
    t = sde.types.get(tid)
    return t["typeName"] if t else str(tid)


def ci_sorted(names):
    return sorted(set(names), key=lambda n: (n.lower(), n))


def resolve_invention(sde, name):
    """Return (productID, t2BlueprintID, [(sourceID, act, runs), ...]) or None."""
    candidates = sde.find_type(name)
    options = []
    for tid in candidates:
        # As a blueprint
        for act in (MANUFACTURING, REACTIONS):
            for pid, _ in sorted(sde.products.get((tid, act), [])):
                options.append((pid, tid))
        # As a product
        for bp, _ in sde.valid_producers(tid):
            options.append((tid, bp))
    for pid, bp in options:
        sources = [
            (src, act, runs)
            for src, act, runs in sde.inventors.get(bp, [])
            if sde.is_published(src)
        ]
        if sources:
            sources.sort(key=lambda x: (x[1] != INVENTION, x[0]))
            return pid, bp, sources
    return None


def chance(base, sci_levels, enc_level, mult):
    factor = 1
    for lvl in sci_levels:
        factor += lvl / 30
    factor += enc_level / 40
    p = base * factor * (1 + mult / 100)
    return min(1.0, max(0.0, p))


def cmd_invention(args):
    sde = SDE(args.sde)
    name = " ".join(args.name) if isinstance(args.name, list) else args.name
    level = args.skill
    res = resolve_invention(sde, name)
    if res is None:
        print(f"Error: no invention found for '{name}'", file=sys.stderr)
        return 1
    pid, bp, sources = res
    t = sde.types[pid]
    group = sde.groups.get(t["groupID"], {})
    cat_name = sde.categories.get(group.get("categoryID"), "")
    tech = sde.tech_level(pid)
    relic_sources = []
    for src, act, runs in sources:
        sname = type_name(sde, src)
        for idx, (prefix, b, r) in enumerate(RELIC_BASELINES):
            if sname.startswith(prefix + " ") or sname == prefix:
                relic_sources.append((idx, sname, src, act, b, r))
                break
    is_t3 = tech == "Tech III" or (tech != "Tech II" and bool(relic_sources))
    if is_t3:
        tech = "Tech III"
    elif tech != "Tech II":
        tech = "Tech II"

    primary_src, primary_act, primary_runs = (
        (relic_sources[0][2], relic_sources[0][3], None) if is_t3 and relic_sources
        else sources[0]
    )
    if is_t3 and relic_sources:
        relic_sources.sort(key=lambda x: (x[0], x[1].lower(), x[2]))
        primary_src, primary_act = relic_sources[0][2], relic_sources[0][3]

    mats = sde.materials.get((primary_src, primary_act), [])
    datacores = [(type_name(sde, m), q) for m, q in mats
                 if type_name(sde, m).startswith("Datacore")]
    if not datacores:
        datacores = [(type_name(sde, m), q) for m, q in mats]
    dc_names = ci_sorted(n for n, _ in datacores)
    per_run = max((q for _, q in datacores), default=0)

    skills = sde.skills.get((primary_src, primary_act), [])
    skill_names = [type_name(sde, sid) for sid, _ in skills]
    enc = [n for n in skill_names if "Encryption Methods" in n]
    sci = [n for n in skill_names if "Encryption Methods" not in n]
    sci_levels = [level] * len(sci)
    enc_level = level if enc else 0

    minutes = math.ceil(sde.activity_time.get((primary_src, primary_act), 0) / 60)

    lines = [
        f"ITEM: {t['typeName']} ({pid})",
        f"Group: {cat_name} > {group.get('groupName', '')}",
        f"Market Group: {sde.market_path(t['marketGroupID'])}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {type_name(sde, primary_src)} ({primary_src})")
    lines += [
        f"Datacores: {', '.join(dc_names)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(ci_sorted(skill_names))}",
        f"Time: {minutes}",
        "Probabilities:",
    ]
    decs = [DECRYPTORS[0]] + sorted(DECRYPTORS[1:], key=lambda d: d[0].lower())

    def fmt_pct(p):
        return f"{round(p * 100, 2):.2f}"

    if is_t3:
        lines.append("| Invented From                | Decryptor                       "
                     "| Probability | Runs | ME | TE |")
        lines.append("|------------------------------|---------------------------------"
                     "|-------------|------|----|----|")
        for _, sname, src, act, base, runs in relic_sources:
            for dname, mult, dr, dme, dte in decs:
                p = chance(base, sci_levels, enc_level, mult)
                lines.append(
                    f"| {sname:<29}| {dname:<32}| {fmt_pct(p):<12}| {runs + dr:<5}"
                    f"| {BASE_ME + dme:<3}| {BASE_TE + dte:<3}|"
                )
    else:
        base = sde.probabilities.get((primary_src, primary_act, bp))
        if base is None:
            base = 0.0
        lines.append("| Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|---------------------------------|-------------|------|----|----|")
        for dname, mult, dr, dme, dte in decs:
            p = chance(base, sci_levels, enc_level, mult)
            lines.append(
                f"| {dname:<32}| {fmt_pct(p):<12}| {primary_runs + dr:<5}"
                f"| {BASE_ME + dme:<3}| {BASE_TE + dte:<3}|"
            )
    print("\n".join(lines))
    return 0


def skill_level(v):
    try:
        i = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError("skill must be an integer 1-5")
    if not 1 <= i <= 5:
        raise argparse.ArgumentTypeError("skill must be an integer 1-5")
    return i


def material_efficiency(v):
    try:
        i = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError("material efficiency must be an integer 0-10")
    if not 0 <= i <= 10:
        raise argparse.ArgumentTypeError("material efficiency must be an integer 0-10")
    return i


def time_efficiency(v):
    try:
        i = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError("time efficiency must be an even integer 0-20")
    if not 0 <= i <= 20 or i % 2:
        raise argparse.ArgumentTypeError("time efficiency must be an even integer 0-20")
    return i


def load_plan_config(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(text) or {}
    except ImportError:
        data = {}
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if ":" in line:
                k, _, v = line.partition(":")
                data[k.strip()] = v.strip()
    if not isinstance(data, dict):
        raise ValueError("config must be a mapping")
    te_bonus = int(data.get("te_bonus", 0) or 0)
    skill = int(data.get("invention_skill", 5) or 5)
    if not 0 <= te_bonus <= 30:
        raise ValueError("te_bonus must be in [0, 30]")
    if not 1 <= skill <= 5:
        raise ValueError("invention_skill must be in [1, 5]")
    split_given = data.get("split_days") is not None
    split_days = Fraction(str(data.get("split_days", 3) if split_given else 3))
    if split_days <= 0 or split_days > 30:
        raise ValueError("split_days must be in (0, 30]")
    comp = data.get("component_bpo_defaults") or {}
    if not isinstance(comp, dict):
        raise ValueError("component_bpo_defaults must be a mapping")
    cme = comp.get("me", 10)
    cte = comp.get("te", 20)
    cme = 10 if cme is None else int(cme)
    cte = 20 if cte is None else int(cte)
    if not 0 <= cme <= 10:
        raise ValueError("component_bpo_defaults.me must be in [0, 10]")
    if not 0 <= cte <= 20:
        raise ValueError("component_bpo_defaults.te must be in [0, 20]")
    return {"te_bonus": te_bonus, "skill": skill, "split_days": split_days,
            "split_given": split_given, "comp_me": cme, "comp_te": cte}


CAPITAL_GROUPS = {
    "Titan", "Dreadnought", "Lancer Dreadnought", "Freighter", "Carrier", "Supercarrier",
    "Capital Industrial Ship", "Jump Freighter", "Force Auxiliary",
}


def is_t1_capital(sde, tid):
    t = sde.types.get(tid)
    if not t:
        return False
    group = sde.groups.get(t["groupID"], {})
    if sde.categories.get(group.get("categoryID"), "") != "Ship":
        return False
    if group.get("groupName", "") not in CAPITAL_GROUPS:
        return False
    return sde.tech_level(tid) == "Tech I"


def split_runs(n, days_per_run, split_days):
    """Return list of (runs, count) for a job of n runs."""
    limit = min(Fraction(30), split_days)
    if n <= 1 or days_per_run <= 0 or days_per_run * n < limit:
        return [(n, 1)]
    # Largest run count whose duration stays strictly below the limit.
    max_runs = math.ceil(limit / days_per_run) - 1
    if max_runs < 1:
        max_runs = 1
    t = -(-n // max_runs)
    b, x = divmod(n, t)
    if b + 1 == max_runs and x > Fraction(t, 2) and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = divmod(n, t)
    out = []
    if x:
        out.append((b + 1, x))
    if t - x:
        out.append((b, t - x))
    return out


def parse_build_string(s):
    """Return dict with name, runs, count, kind, me, te, decryptor, relic."""
    import re

    s = " ".join(s.split())
    count = 1
    m = re.match(r"^(.*?)\s+x(\d+)$", s)
    if m:
        s, count = m.group(1), int(m.group(2))
    out = {"count": count, "me": 0, "te": 0, "decryptor": None, "relic": None,
           "kind": "item", "runs": 1}
    m = re.match(r"^(.+?) (\d+) (-?\d+) (-?\d+)$", s)
    if m:
        out.update(name=m.group(1), runs=int(m.group(2)), me=int(m.group(3)),
                   te=int(m.group(4)), kind="normal")
        return out
    for dname in sorted((d[0] for d in DECRYPTORS), key=len, reverse=True):
        m = re.match(r"^(.+?) (\d+) " + re.escape(dname) + r"(?: (.+))?$", s)
        if m:
            out.update(name=m.group(1), runs=int(m.group(2)), decryptor=dname,
                       relic=m.group(3), kind="re" if m.group(3) else "invention")
            return out
    m = re.match(r"^(.+?) (\d+)$", s)
    if m:
        out.update(name=m.group(1), runs=int(m.group(2)))
        return out
    out["name"] = s
    return out


def format_buy_volume(vol):
    d = Decimal(vol)
    s = format(d.normalize(), "f") if d != 0 else "0"
    if "." not in s:
        s += ".0"
    return s


def resolve_product(sde, name):
    for tid in sde.find_type(name):
        prods = sde.valid_producers(tid)
        if prods:
            return tid, prods[0][0], prods[0][1]
    res = sde.resolve(name)
    if res:
        return res[0], res[1], res[2]
    return None


def load_item_list(sde, path):
    """Parse '{Item Name} {Quantity} ...' lines into {typeID: quantity}."""
    import re

    out = {}
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            tokens = line.split()
            num_idx = [i for i, t in enumerate(tokens)
                       if i > 0 and re.fullmatch(r"\d[\d,_]*", t)]
            chosen = None
            for i in num_idx:
                name = " ".join(tokens[:i])
                ids = sde.find_type(name) or sde.name_to_ids.get(name, [])
                if ids:
                    chosen = (ids[0], int(re.sub(r"[,_]", "", tokens[i])))
                    break
            if chosen is None:
                continue
            tid, q = chosen
            out[tid] = out.get(tid, 0) + q
    return out


def invention_for_target(sde, tid, skill):
    """Invention parameters (no decryptor) for an inventable item, or None."""
    rec = sde.valid_producers(tid)
    if not rec:
        return None
    bp = rec[0][0]
    sources = [(s, a, r) for s, a, r in sde.inventors.get(bp, []) if sde.is_published(s)]
    if not sources:
        return None
    relic_sources = []
    for src, act, sruns in sources:
        sname = type_name(sde, src)
        for idx, (prefix, b, r) in enumerate(RELIC_BASELINES):
            if sname.startswith(prefix + " ") or sname == prefix:
                relic_sources.append((idx, sname.lower(), src, act, b, r))
                break
    if relic_sources:
        relic_sources.sort()
        _, _, src, act, base, sruns = relic_sources[0]
        relic = True
    else:
        sources.sort(key=lambda x: (x[1] != INVENTION, x[0]))
        src, act, sruns = sources[0]
        base = sde.probabilities.get((src, act, bp)) or 0.0
        relic = False
    snames = [type_name(sde, sid) for sid, _ in sde.skills.get((src, act), [])]
    n_sci = len([n for n in snames if "Encryption Methods" not in n])
    enc_level = skill if any("Encryption Methods" in n for n in snames) else 0
    p = chance(base, [skill] * n_sci, enc_level, 0)
    if p <= 0 or sruns <= 0:
        return None
    return src, act, sruns, p, relic


def cmd_plan(args):
    try:
        cfg = load_plan_config(args.config)
    except (OSError, ValueError, TypeError, ArithmeticError) as e:
        print(f"Error: invalid config: {e}", file=sys.stderr)
        return 1
    te_bonus, skill = cfg["te_bonus"], cfg["skill"]
    build_all = bool(getattr(args, "build_all", False))
    do_split = build_all or cfg["split_given"]
    sde = SDE(args.sde)
    build = " ".join(args.build) if isinstance(args.build, list) else args.build
    spec = parse_build_string(build)
    name = spec["name"]
    runs, count = spec["runs"], spec["count"]
    buy = {}

    def add(tid, qty):
        if qty > 0:
            buy[tid] = buy.get(tid, 0) + qty

    if spec["kind"] in ("invention", "re"):
        res = resolve_invention(sde, name)
        if res is None:
            print(f"Error: no invention found for '{name}'", file=sys.stderr)
            return 1
        pid, bp, sources = res
        dec = next(d for d in DECRYPTORS if d[0] == spec["decryptor"])
        _, mult, dr, dme, dte = dec
        if spec["kind"] == "re":
            chosen = None
            for src, act, sruns in sources:
                if type_name(sde, src) == spec["relic"]:
                    chosen = (src, act, sruns)
                    break
            if chosen is None:
                print(f"Error: relic '{spec['relic']}' cannot produce '{name}'",
                      file=sys.stderr)
                return 1
            src, act, sruns = chosen
            rname = type_name(sde, src)
            base = sde.probabilities.get((src, act, bp))
            for prefix, b, r in RELIC_BASELINES:
                if rname.startswith(prefix + " ") or rname == prefix:
                    base, sruns = b, r
                    break
            if base is None:
                base = 0.0
        else:
            src, act, sruns = sources[0]
            base = sde.probabilities.get((src, act, bp)) or 0.0
        skills = sde.skills.get((src, act), [])
        snames = [type_name(sde, sid) for sid, _ in skills]
        n_sci = len([n for n in snames if "Encryption Methods" not in n])
        enc_level = skill if any("Encryption Methods" in n for n in snames) else 0
        p = chance(base, [skill] * n_sci, enc_level, mult)
        bp_runs = max(1, sruns + dr)
        me, te = BASE_ME + dme, BASE_TE + dte
        total_runs = runs * count
        if p <= 0:
            print("Error: invention probability is zero", file=sys.stderr)
            return 1
        attempts = math.ceil(Fraction(total_runs) / (Fraction(bp_runs) * Fraction(p)))
        for mid, mq in sde.materials.get((src, act), []):
            add(mid, mq * attempts)
        if spec["decryptor"] != "None":
            ids = sde.find_type(spec["decryptor"]) or sde.name_to_ids.get(spec["decryptor"], [])
            if ids:
                add(ids[0], attempts)
        if spec["kind"] == "re":
            add(src, attempts)
    else:
        res = resolve_product(sde, name)
        if res is None:
            print(f"Error: no recipe found for '{name}'", file=sys.stderr)
            return 1
        pid, bp, act = res
        me, te = spec["me"], spec["te"]
        if act != MANUFACTURING:
            me = te = 0

    act = MANUFACTURING
    for a in (MANUFACTURING, REACTIONS):
        if sde.products.get((bp, a)):
            act = a
            break
    if act != MANUFACTURING:
        me = te = 0

    def per_run_days(b, a, t_eff):
        base_time = sde.activity_time.get((b, a), 0)
        return (Fraction(base_time) * Fraction(100 - t_eff, 100)
                * Fraction(100 - te_bonus, 100) / 86400)

    def job_materials(b, a, m_eff, r):
        out = []
        for mid, mq in sde.materials.get((b, a), []):
            if mq <= 0:
                continue
            if a == MANUFACTURING:
                q = max(r, math.ceil(Fraction(mq) * Fraction(100 - m_eff, 100) * r))
            else:
                q = mq * r
            out.append((mid, q))
        return out

    def make_jobs(b, a, t_eff, r, cnt):
        dpr = per_run_days(b, a, t_eff)
        if do_split:
            parts = split_runs(r, dpr, cfg["split_days"])
        else:
            parts = [(r, 1)]
        return [(jr, jc * cnt, dpr) for jr, jc in parts]

    job_rows = {}
    demand = {}

    def run_jobs(b, a, m_eff, t_eff, r, cnt):
        for jr, jc, dpr in make_jobs(b, a, t_eff, r, cnt):
            days = round(float(dpr * jr), 2)
            key = (type_name(sde, b), jr, days)
            job_rows[key] = job_rows.get(key, 0) + jc
            for mid, q in job_materials(b, a, m_eff, jr):
                demand[mid] = demand.get(mid, 0) + q * jc

    run_jobs(bp, act, me, te, runs, count)
    for tid, q in buy.items():
        demand[tid] = demand.get(tid, 0) + q
    buy.clear()

    stocks = {}
    targets = {}
    try:
        if getattr(args, "stocks", None):
            stocks = load_item_list(sde, args.stocks)
        if getattr(args, "targets", None):
            targets = load_item_list(sde, args.targets)
    except OSError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    recipe_cache = {}

    def recipe_for(tid):
        if tid not in recipe_cache:
            prods = sde.valid_producers(tid)
            if not prods:
                recipe_cache[tid] = None
            else:
                b, a = prods[0]
                qty = 0
                for p_, q_ in sde.products.get((b, a), []):
                    if p_ == tid:
                        qty = q_
                        break
                recipe_cache[tid] = (b, a, qty) if qty > 0 else None
        return recipe_cache[tid]

    def expandable(tid):
        if not recipe_for(tid):
            return False
        if tid == pid and tid not in targets:
            return False
        return build_all or tid in targets

    order = []
    state = {}

    def visit(tid):
        if state.get(tid) is not None:
            return
        state[tid] = 1
        rec = recipe_for(tid)
        if rec and build_all:
            for mid, _ in sde.materials.get((rec[0], rec[1]), []):
                if expandable(mid) and state.get(mid) != 1:
                    visit(mid)
        state[tid] = 2
        order.append(tid)

    sys.setrecursionlimit(max(10000, sys.getrecursionlimit()))
    for mid, _ in sde.materials.get((bp, act), []):
        if expandable(mid):
            visit(mid)
    for tid in targets:
        if expandable(tid):
            visit(tid)
    order.reverse()
    if not build_all:
        # Targets may consume other targets; order consumers first.
        tset = set(order)
        deps = {}
        for tid in order:
            rec = recipe_for(tid)
            deps[tid] = {m for m, _ in sde.materials.get((rec[0], rec[1]), [])
                         if m in tset and m != tid}
        ordered, done = [], set()

        def tvisit(tid, stack):
            if tid in done or tid in stack:
                return
            stack.add(tid)
            for d in deps[tid]:
                tvisit(d, stack)
            stack.discard(tid)
            done.add(tid)
            ordered.append(tid)

        for tid in order:
            tvisit(tid, set())
        order = list(reversed(ordered))

    produced = {}
    used = {}
    for tid in order:
        need = demand.pop(tid, 0)
        used[tid] = used.get(tid, 0) + need
        make = need + targets.get(tid, 0) - stocks.get(tid, 0)
        if make <= 0:
            continue
        b, a, qty = recipe_for(tid)
        n = -(-make // qty)
        inv = None
        if tid in targets and a == MANUFACTURING:
            inv = invention_for_target(sde, tid, skill)
        if inv is not None:
            i_src, i_act, i_runs, i_p, relic = inv
            attempts = math.ceil(Fraction(n) / (Fraction(i_runs) * Fraction(i_p)))
            for mid, mq in sde.materials.get((i_src, i_act), []):
                if mq > 0:
                    demand[mid] = demand.get(mid, 0) + mq * attempts
            if relic:
                demand[i_src] = demand.get(i_src, 0) + attempts
            c_me, c_te = BASE_ME, BASE_TE
        elif a != MANUFACTURING or is_t1_capital(sde, tid):
            c_me = c_te = 0
        else:
            c_me, c_te = cfg["comp_me"], cfg["comp_te"]
        run_jobs(b, a, c_me, c_te, n, 1)
        produced[tid] = n * qty

    for tid in targets:
        if tid not in used and tid not in demand:
            demand[tid] = 0
    for tid, q in demand.items():
        used[tid] = used.get(tid, 0) + q
        add(tid, q + targets.get(tid, 0) - stocks.get(tid, 0))
    os.makedirs(args.output, exist_ok=True)
    rows = []
    for tid in set(buy) | set(produced) | {t for t, q in used.items() if q > 0}:
        qty = buy.get(tid, 0)
        vol = Decimal(str(sde.volume(tid))) * qty if tid in sde.types else Decimal(0)
        start = stocks.get(tid, 0)
        end = start + qty + produced.get(tid, 0) - used.get(tid, 0)
        if qty <= 0 and end == start and not (start > 0 and used.get(tid, 0) > 0):
            continue
        rows.append((type_name(sde, tid), qty, format_buy_volume(vol), start, end))
    rows.sort(key=lambda r: r[0])
    with open(os.path.join(args.output, "materials.csv"), "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        for row in rows:
            w.writerow(list(row))
    jobs = [(k[0], k[1], k[2], c) for k, c in job_rows.items()]
    jobs.sort(key=lambda j: (j[0], j[1], j[3], float(j[2])))
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for j in jobs:
            w.writerow(list(j))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--material-efficiency", "-me", type=material_efficiency, default=0,
                   help="Material efficiency 0-10")
    p.add_argument("--time-efficiency", "-te", type=time_efficiency, default=0,
                   help="Time efficiency, even integer 0-20")
    p.add_argument("--display-waste", "-waste", action="store_true",
                   help="Display waste due to ME not being max")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--skill", type=skill_level, default=5, help="Skill level 1-5")
    p = sub.add_parser("plan", help="Create a build plan")
    p.add_argument("build", nargs="+", help="Build string")
    p.add_argument("--config", required=True, help="YAML build config file")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--output", required=True, help="Output directory")
    p.add_argument("--build-all", action="store_true",
                   help="Build all buildable items in the tree")
    p.add_argument("--stocks", help="File listing items currently on hand")
    p.add_argument("--targets", help="File listing desired stock levels")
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
