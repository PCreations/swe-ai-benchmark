#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import math
import os
import re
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


def load_yaml_config(path):
    import yaml  # type: ignore

    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        data = {}
    return data


def compute_skill_factor(skill_names, level):
    factor = 1
    for n in skill_names:
        if "Encryption" not in n:
            factor += level / 30
    for n in skill_names:
        if "Encryption" in n:
            factor += level / 40
    return factor


DECRYPTOR_MAP = {d[0]: d for d in DECRYPTORS}


class PlanError(Exception):
    pass


def is_relic(sde, bp, act):
    if act == REVERSE_ENGINEERING:
        return True
    name = sde.types.get(bp, {}).get("typeName", "")
    return relic_quality(name) is not None and bp not in sde.bp_products


def parse_build_string(sde, inv, text):
    """Return dict describing the build request."""
    tokens = text.split()
    if not tokens:
        raise PlanError("empty build string")
    jobs = 1
    m = re.fullmatch(r"[xX](\d+)", tokens[-1])
    if m and len(tokens) > 1:
        jobs = int(m.group(1))
        tokens = tokens[:-1]
    if jobs < 1:
        raise PlanError("number of jobs must be positive")

    def is_int(t):
        return re.fullmatch(r"\d+", t) is not None

    def product_of(name):
        tid = sde.find_type(name)
        if tid is None:
            return None
        return tid if sde.sources_for(tid) else None

    relic_names = set()
    for srcs in inv.sources.values():
        for bp, act, _ in srcs:
            if bp in sde.types and is_relic(sde, bp, act):
                relic_names.add(sde.types[bp]["typeName"])

    candidates = []
    n = len(tokens)
    # Invention / reverse engineering: name runs decryptor [relic]
    for i in range(1, n):
        if not is_int(tokens[i]):
            continue
        rest = tokens[i + 1:]
        for j in range(1, len(rest) + 1):
            dec = " ".join(rest[:j])
            if dec not in DECRYPTOR_MAP:
                continue
            relic = " ".join(rest[j:])
            if relic and relic not in relic_names:
                continue
            candidates.append({
                "kind": "re" if relic else "invention",
                "name": " ".join(tokens[:i]), "runs": int(tokens[i]),
                "decryptor": dec, "relic": relic or None,
            })
    # Normal: name runs me te
    if n >= 4 and all(is_int(t) for t in tokens[-3:]):
        candidates.append({
            "kind": "normal", "name": " ".join(tokens[:-3]), "runs": int(tokens[-3]),
            "me": int(tokens[-2]), "te": int(tokens[-1]),
        })
    # Item: name [runs]
    if n >= 2 and is_int(tokens[-1]):
        candidates.append({"kind": "normal", "name": " ".join(tokens[:-1]),
                           "runs": int(tokens[-1]), "me": 0, "te": 0})
    candidates.append({"kind": "normal", "name": " ".join(tokens), "runs": 1, "me": 0, "te": 0})

    for c in candidates:
        prod = product_of(c["name"])
        if prod is None:
            continue
        if c["runs"] < 1:
            raise PlanError("runs per job must be positive")
        c["product"] = prod
        c["jobs"] = jobs
        return c
    raise PlanError(f"could not parse build string '{text}'")


def plan_material_amount(qty, runs, me, act):
    if act != MANUFACTURING:
        return qty * runs
    # max(runs, ceil(qty * runs * (1 - ME/100))) with exact arithmetic
    return max(runs, -(-(qty * runs * (100 - me)) // 100))


def fmt_buy_volume(sde, tid, amount):
    try:
        vol = Decimal(str(sde.types[tid].get("volume", "0")))
    except InvalidOperation:
        vol = Decimal(0)
    return repr(float(round(vol * amount, 4)))


def fmt_days(seconds):
    d = (Decimal(seconds) / Decimal(86400)).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")
    return repr(float(d))


def cmd_plan(args):
    sde = SDE(args.sde)
    inv = InventionData(sde)
    config = load_yaml_config(args.config) if args.config else {}
    te_bonus = config.get("te_bonus", 0) or 0
    inv_skill = config.get("invention_skill", 5) or 5
    try:
        req = parse_build_string(sde, inv, args.build)
    except PlanError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    prod = req["product"]
    bp, act = sde.sources_for(prod)[0]
    runs, jobs = req["runs"], req["jobs"]

    def tname(i):
        return sde.types[i]["typeName"] if i in sde.types else str(i)

    buy = {}

    def add(tid, amount):
        if amount > 0:
            buy[tid] = buy.get(tid, 0) + amount

    def invention_params(b, total_runs, decryptor, relic_name=None, kind="invention"):
        """Add invention materials for total_runs of blueprint b; return (me, te)."""
        _, mult, dr, dme, dte = DECRYPTOR_MAP[decryptor]
        all_srcs = list(inv.sources.get(b, []))
        if kind == "re":
            relic_id = sde.find_type(relic_name)
            srcs = [s for s in all_srcs if s[0] == relic_id]
            if not srcs:
                raise PlanError(f"'{relic_name}' cannot reverse engineer '{tname(sde.bp_products[b][MANUFACTURING][0][0])}'")
            src = srcs[0]
            q = relic_quality(relic_name)
            if q:
                base, max_runs = RELIC_BASE[q]
            else:
                base, max_runs = inv.prob.get((src[0], src[1], b), 0.0), src[2]
        else:
            inv_srcs = [s for s in all_srcs if not is_relic(sde, s[0], s[1])]
            srcs = [s for s in inv_srcs if sde.is_published(s[0])] or inv_srcs
            if not srcs:
                raise PlanError("item cannot be invented")
            src = sorted(srcs, key=lambda s: s[0])[0]
            base, max_runs = inv.prob.get((src[0], src[1], b), 0.0), src[2]
        max_runs += dr
        skill_names = sorted((tname(s) for s in inv.skills.get((src[0], src[1]), [])),
                             key=lambda n: (n.lower(), n))
        prob = base * compute_skill_factor(skill_names, inv_skill) * (1 + mult / 100)
        prob = min(1.0, max(0.0, prob))
        if prob <= 0 or max_runs <= 0:
            raise PlanError("invention is impossible")
        successes = math.ceil(total_runs / max_runs)
        attempts = math.ceil(successes / prob)
        for mid, qty in inv.materials.get((src[0], src[1]), {}).items():
            add(mid, qty * attempts)
        if decryptor != "None":
            did = sde.find_type(decryptor)
            if did is not None:
                add(did, attempts)
        if kind == "re":
            add(src[0], attempts)
        return 2 + dme, 4 + dte

    def target_invention(b):
        """For an inventable target blueprint, return (kind, relic_name) or None."""
        srcs = inv.sources.get(b, [])
        if not srcs:
            return None
        if any(not is_relic(sde, s[0], s[1]) for s in srcs):
            return ("invention", None)
        relics = sorted(
            (tname(s[0]) for s in srcs if s[0] in sde.types),
            key=lambda n: (RELIC_ORDER.index(relic_quality(n)) if relic_quality(n) else 99, n.lower()))
        return ("re", relics[0]) if relics else None

    try:
        if req["kind"] == "normal":
            me, te = req["me"], req["te"]
        else:
            me, te = invention_params(bp, runs * jobs, req["decryptor"], req.get("relic"), req["kind"])
    except PlanError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if act != MANUFACTURING:
        te = 0
    split_days = min(30.0, float(config.get("split_days", 3.0) if config.get("split_days") is not None else 3.0))
    comp = config.get("component_bpo_defaults") or {}
    comp_me = comp.get("me", 10) if comp.get("me") is not None else 10
    comp_te = comp.get("te", 20) if comp.get("te") is not None else 20
    build_all = bool(getattr(args, "build_all", False))
    try:
        stocks = load_item_list(sde, args.stocks) if getattr(args, "stocks", None) else {}
        targets = load_item_list(sde, args.targets) if getattr(args, "targets", None) else {}
    except (OSError, PlanError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    def should_build(tid):
        if tid == prod:
            return tid in targets and sde.is_buildable(tid)
        return sde.is_buildable(tid) and (build_all or tid in targets)

    job_counts = {}  # (bp, runs) -> [count, seconds]

    def job_seconds(b, a, r, t):
        base = sde.activity_time.get((b, a), 0)
        return (Decimal(base * r) * Decimal(100 - t) / 100
                * (Decimal(100) - Decimal(str(te_bonus))) / 100)

    def schedule(b, a, n, t, count=1):
        """Split n runs of blueprint b into jobs; return list of (runs, count)."""
        groups = split_runs(sde, b, a, n, t, te_bonus, split_days) if build_all else [(n, 1)]
        groups = [(r, c * count) for r, c in groups if c > 0 and r > 0]
        for r, c in groups:
            entry = job_counts.setdefault((b, r), [0, job_seconds(b, a, r, t)])
            entry[0] += c
        return groups

    root_groups = schedule(bp, act, runs, te, jobs)
    demand = {}
    for mid, qty in sde.materials.get((bp, act), {}).items():
        amount = sum(plan_material_amount(qty, r, me, act) * c for r, c in root_groups)
        if should_build(mid):
            demand[mid] = demand.get(mid, 0) + amount
        else:
            add(mid, amount)

    produced = {}
    # Topological order: every item is processed after all of its consumers.
    order, state = [], {}

    def visit(tid):
        stack = [(tid, False)]
        while stack:
            node, done = stack.pop()
            if done:
                state[node] = 2
                order.append(node)
                continue
            if state.get(node):
                continue
            state[node] = 1
            stack.append((node, True))
            b, a = sde.sources_for(node)[0]
            for m in sde.materials.get((b, a), {}):
                if should_build(m) and not state.get(m):
                    stack.append((m, False))

    for tid in sorted(set(demand) | {t for t in targets if should_build(t)}):
        visit(tid)
    order.reverse()
    try:
        for tid in order:
            consumed = demand.get(tid, 0)
            need = consumed + targets.get(tid, 0) - stocks.get(tid, 0)
            if need <= 0:
                continue
            b, a = sde.sources_for(tid)[0]
            out = 0
            for p, q in sde.bp_products.get(b, {}).get(a, []):
                if p == tid:
                    out = q
                    break
            if out <= 0:
                add(tid, demand.pop(tid, 0))
                continue
            n = -(-need // out)
            produced[tid] = n * out
            inv_kind = target_invention(b) if (tid in targets and a == MANUFACTURING) else None
            if inv_kind is not None:
                cme, cte = invention_params(b, n, "None", inv_kind[1], inv_kind[0])
            elif a != MANUFACTURING or is_t1_capital(sde, tid):
                cme, cte = 0, 0
            else:
                cme, cte = comp_me, comp_te
            if a != MANUFACTURING:
                cte = 0
            groups = schedule(b, a, n, cte)
            for mid, qty in sde.materials.get((b, a), {}).items():
                amount = sum(plan_material_amount(qty, r, cme, a) * c for r, c in groups)
                if should_build(mid) and mid in state:
                    demand[mid] = demand.get(mid, 0) + amount
                else:
                    add(mid, amount)
    except PlanError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    os.makedirs(args.output, exist_ok=True)
    universe = set(buy) | set(demand) | set(produced) | set(targets) | set(stocks)
    rows_out = []
    for tid in universe:
        start = stocks.get(tid, 0)
        if tid in produced or tid in demand:
            consumed = demand.get(tid, 0)
            to_buy = 0
            end = start + produced.get(tid, 0) - consumed
        else:
            consumed = buy.get(tid, 0)
            to_buy = max(0, consumed + targets.get(tid, 0) - start)
            end = start + to_buy - consumed
        if to_buy > 0 or end != start or (start > 0 and (consumed > 0 or produced.get(tid, 0) > 0)):
            rows_out.append((tname(tid), tid, to_buy, start, end))
    rows_out.sort(key=lambda r: r[0])
    with open(os.path.join(args.output, "materials.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        for name, tid, to_buy, start, end in rows_out:
            w.writerow([name, to_buy, fmt_buy_volume(sde, tid, to_buy), start, end])

    job_rows = [(tname(b), r, c, fmt_days(s)) for (b, r), (c, s) in job_counts.items()]
    job_rows.sort(key=lambda r: (r[0], r[1], r[2], Decimal(r[3])))
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for name, r, c, d in job_rows:
            w.writerow([name, r, d, c])
    return 0


def load_item_list(sde, path):
    """Parse lines of '{Item Name} {Quantity} ...' into {type_id: quantity}."""
    result = {}
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            tokens = raw.split()
            if not tokens:
                continue
            found = None
            fallback = None
            for i in range(1, len(tokens)):
                qtxt = tokens[i].replace(",", "").replace("_", "")
                if not re.fullmatch(r"\d+", qtxt):
                    continue
                name = " ".join(tokens[:i])
                tid = sde.find_type(name)
                if tid is not None:
                    found = (tid, int(qtxt))
                    break
                if fallback is None:
                    fallback = name
            if found is None:
                if fallback is not None or len(tokens) > 1:
                    print(f"Warning: unknown item in '{path}': {raw.strip()}", file=sys.stderr)
                continue
            tid, qty = found
            result[tid] = result.get(tid, 0) + qty
    return result


def is_t1_capital(sde, tid):
    cat, _ = sde.category_group(tid)
    return (cat == "Ship" and sde.tech_level(tid) == "Tech I"
            and "Capital Ships" in sde.market_path(tid).split(" > "))


def split_runs(sde, bp, act, n, te, te_bonus, split_days):
    """Split n runs into jobs that do not exceed split_days; return [(runs, count)]."""
    from fractions import Fraction
    base = sde.activity_time.get((bp, act), 0)
    days_per_run = (Fraction(base) * (100 - Fraction(str(te))) * (100 - Fraction(str(te_bonus)))
                    / (10000 * 86400))
    limit = Fraction(str(split_days))
    # A job reaching the threshold is split; split jobs stay strictly below it.
    if n <= 1 or days_per_run <= 0 or n * days_per_run < limit:
        return [(n, 1)]
    max_runs = math.ceil(limit / days_per_run) - 1
    max_runs = max(1, max_runs)
    t = -(-n // max_runs)
    b, x = n // t, n % t
    if b + 1 == max_runs and x > t / 2 and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = n // t, n % t
    return [(b + 1, x), (b, t - x)]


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
    p = sub.add_parser("plan", help="Create a build plan")
    p.add_argument("build", nargs="+", help="Build string")
    p.add_argument("--config", required=False, default=None, help="YAML build config")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--output", required=True, help="Output directory")
    p.add_argument("--build-all", dest="build_all", action="store_true",
                   help="Build all buildable components in the tree")
    p.add_argument("--stocks", default=None, help="Stockpile file of '{Item} {Qty}' lines")
    p.add_argument("--targets", default=None, help="Stock target file of '{Item} {Qty}' lines")
    args = parser.parse_args(argv)
    if args.command == "plan":
        args.build = " ".join(args.build)
        return cmd_plan(args)
    if args.command not in ("recipe", "invention"):
        parser.print_help()
        return 1
    args.name = " ".join(args.name)
    if args.command == "invention":
        return cmd_invention(args)
    return cmd_recipe(args)


if __name__ == "__main__":
    sys.exit(main())
