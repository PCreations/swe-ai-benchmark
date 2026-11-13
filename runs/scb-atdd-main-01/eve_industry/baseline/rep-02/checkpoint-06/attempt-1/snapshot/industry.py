#!/usr/bin/env python3
"""EVE Online industry planning CLI using the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import math
import os
import sys
from decimal import Decimal, InvalidOperation
from fractions import Fraction

csv.field_size_limit(sys.maxsize)

MANUFACTURING = 1
REACTIONS = 11
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {"Tech I", "Tech II", "Tech III"}


def none_or(value, conv=int):
    if value is None:
        return None
    value = value.strip()
    if value == "" or value == "None":
        return None
    try:
        return conv(value)
    except (ValueError, InvalidOperation):
        try:
            return conv(float(value))
        except Exception:
            return None


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if not os.path.exists(path):
        alt = path[:-4] if path.endswith(".bz2") else path
        if os.path.exists(alt):
            with open(alt, newline="", encoding="utf-8") as fh:
                yield from csv.DictReader(fh)
            return
        raise FileNotFoundError(path)
    with bz2.open(path, "rt", newline="", encoding="utf-8") as fh:
        yield from csv.DictReader(fh)


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # type: ignore

        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        for k, v in data.items():
            try:
                result[str(k)] = Decimal(str(v))
            except InvalidOperation:
                pass
        return result
    except ImportError:
        pass
    with open(path, encoding="utf-8") as fh:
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
                pass
    return result


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = none_or(r["typeID"])
            if tid is None:
                continue
            published = none_or(r.get("published"), int) == 1
            self.types[tid] = {
                "id": tid,
                "name": r["typeName"],
                "group": none_or(r["groupID"]),
                "volume": none_or(r.get("volume"), Decimal),
                "published": published,
                "market": none_or(r.get("marketGroupID")),
            }
            if published:
                self.name_to_id.setdefault(r["typeName"], tid)

        self.groups = {}
        for r in read_csv(path, "invGroups.csv.bz2"):
            self.groups[none_or(r["groupID"])] = (none_or(r["categoryID"]), r["groupName"])
        self.categories = {}
        for r in read_csv(path, "invCategories.csv.bz2"):
            self.categories[none_or(r["categoryID"])] = r["categoryName"]
        self.market_groups = {}
        for r in read_csv(path, "invMarketGroups.csv.bz2"):
            self.market_groups[none_or(r["marketGroupID"])] = (
                none_or(r["parentGroupID"]),
                r["marketGroupName"],
            )
        self.meta_group_names = {}
        for r in read_csv(path, "invMetaGroups.csv.bz2"):
            self.meta_group_names[none_or(r["metaGroupID"])] = r["metaGroupName"]
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta_types[none_or(r["typeID"])] = none_or(r["metaGroupID"])

        self.bp_products = {}
        self.product_bps = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = none_or(r["activityID"])
            if act not in ACTIVITY_NAMES:
                continue
            bp = none_or(r["typeID"])
            prod = none_or(r["productTypeID"])
            qty = none_or(r["quantity"]) or 0
            self.bp_products.setdefault(bp, {})[act] = (prod, qty)
            self.product_bps.setdefault(prod, []).append((bp, act))

        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            act = none_or(r["activityID"])
            if act in ACTIVITY_NAMES:
                self.times[(none_or(r["typeID"]), act)] = none_or(r["time"]) or 0

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = none_or(r["activityID"])
            if act not in ACTIVITY_NAMES:
                continue
            key = (none_or(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (none_or(r["materialTypeID"]), none_or(r["quantity"]) or 0)
            )

        self.ship_volumes = load_ship_volumes(path)

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def blueprints_for(self, product_id):
        cands = [
            (bp, act)
            for bp, act in self.product_bps.get(product_id, [])
            if self.is_published(bp)
        ]
        cands.sort(key=lambda x: (x[1], x[0]))
        return cands

    def is_buildable(self, tid):
        return bool(self.blueprints_for(tid))

    def category_group(self, tid):
        gid = self.types[tid]["group"]
        cat_id, group_name = self.groups.get(gid, (None, ""))
        return self.categories.get(cat_id, ""), group_name

    def market_path(self, tid):
        mg = self.types[tid]["market"]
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
        name = self.meta_group_names.get(self.meta_types.get(tid))
        return name if name in TECH_LEVELS else "Tech I"

    def volume(self, tid):
        cat, group = self.category_group(tid)
        if cat == "Ship" and group in self.ship_volumes:
            return self.ship_volumes[group]
        return self.types[tid]["volume"] or Decimal(0)


def format_volume(vol):
    s = format(Decimal(vol).normalize(), "f")
    if "." in s:
        whole, frac = s.split(".")
        frac = frac.rstrip("0")
    else:
        whole, frac = s, ""
    return f"{whole}.{frac.ljust(2, '0')}"


def resolve(sde, name):
    tid = sde.name_to_id.get(name)
    if tid is None:
        raise SystemExit(f"Error: item '{name}' not found")
    if tid in sde.bp_products:
        acts = sde.bp_products[tid]
        act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
        return acts[act][0], tid, act
    bps = sde.blueprints_for(tid)
    if not bps:
        bps = sorted(sde.product_bps.get(tid, []), key=lambda x: (x[1], x[0]))
    if not bps:
        raise SystemExit(f"Error: no recipe found for '{name}'")
    bp, act = bps[0]
    return tid, bp, act


def cmd_recipe(args):
    sde = SDE(args.sde)
    product, bp, act = resolve(sde, args.name)
    if product not in sde.types:
        raise SystemExit("Error: product type missing from SDE")
    cat, group = sde.category_group(product)
    qty = sde.bp_products[bp][act][1]
    me = getattr(args, "material_efficiency", 0) or 0
    te = getattr(args, "time_efficiency", 0) or 0
    show_waste = bool(getattr(args, "display_waste", False))
    runs = 1
    seconds = math.ceil(Fraction(sde.times.get((bp, act), 0)) * (1 - Fraction(te, 100)))
    minutes = math.ceil(Fraction(seconds, 60))

    def needed(base, eff):
        if act != MANUFACTURING:
            eff = 0
        return math.ceil(max(Fraction(1), base * (1 - Fraction(eff, 100)) * runs))

    mats = []
    for mid, mq in sde.materials.get((bp, act), []):
        t = sde.types.get(mid)
        mname = t["name"] if t else str(mid)
        amount = needed(mq, me)
        waste = amount - needed(mq, 10)
        mats.append((mname, amount, "Yes" if sde.is_buildable(mid) else "No", waste))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))

    lines = [
        f"ITEM: {sde.types[product]['name']} ({product})",
        f"Group: {cat} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {format_volume(sde.volume(product))}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    if show_waste:
        lines += ["| Item | Quantity | Waste | Buildable |", "|:-:|:---:|:---:|---:|"]
    else:
        lines += ["| Item | Quantity | Buildable |", "|:-:|:---:|---:|"]
    for mname, mq, b, w in mats:
        if show_waste:
            lines.append(f"| {mname} | {mq} | {w} | {b} |")
        else:
            lines.append(f"| {mname} | {mq} | {b} |")
    print("\n".join(lines))


INVENTION = 8
REVERSE_ENGINEERING = 7
INVENTION_ACTS = (INVENTION, REVERSE_ENGINEERING)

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
RELIC_BASE = {
    "Intact": (Fraction(26, 100), 20),
    "Malfunctioning": (Fraction(21, 100), 10),
    "Wrecked": (Fraction(14, 100), 3),
}
RELIC_ORDER = ["Intact", "Malfunctioning", "Wrecked"]


def load_invention(sde):
    """Load invention / reverse engineering data from the SDE."""
    path = sde.path
    inv_sources = {}  # target blueprint -> list of (source bp, act, runs)
    for r in read_csv(path, "industryActivityProducts.csv.bz2"):
        act = none_or(r["activityID"])
        if act not in INVENTION_ACTS:
            continue
        inv_sources.setdefault(none_or(r["productTypeID"]), []).append(
            (none_or(r["typeID"]), act, none_or(r["quantity"]) or 0)
        )
    probs = {}
    try:
        for r in read_csv(path, "industryActivityProbabilities.csv.bz2"):
            act = none_or(r["activityID"])
            if act not in INVENTION_ACTS:
                continue
            try:
                val = Fraction(Decimal((r.get("probability") or "").strip()))
            except (InvalidOperation, ValueError):
                continue
            probs[(none_or(r["typeID"]), act, none_or(r["productTypeID"]))] = val
    except FileNotFoundError:
        pass
    times = {}
    for r in read_csv(path, "industryActivity.csv.bz2"):
        act = none_or(r["activityID"])
        if act in INVENTION_ACTS:
            times[(none_or(r["typeID"]), act)] = none_or(r["time"]) or 0
    mats = {}
    for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
        act = none_or(r["activityID"])
        if act in INVENTION_ACTS:
            mats.setdefault((none_or(r["typeID"]), act), []).append(
                (none_or(r["materialTypeID"]), none_or(r["quantity"]) or 0)
            )
    skills = {}
    for r in read_csv(path, "industryActivitySkills.csv.bz2"):
        act = none_or(r["activityID"])
        if act in INVENTION_ACTS:
            skills.setdefault((none_or(r["typeID"]), act), []).append(
                (none_or(r["skillID"]), none_or(r["level"]) or 0)
            )
    return inv_sources, probs, times, mats, skills


def resolve_invention_target(sde, name):
    """Return (product typeID, manufacturing blueprint typeID)."""
    tid = sde.name_to_id.get(name)
    if tid is None:
        raise SystemExit(f"Error: item '{name}' not found")
    if tid in sde.bp_products and MANUFACTURING in sde.bp_products[tid]:
        return sde.bp_products[tid][MANUFACTURING][0], tid
    bps = [bp for bp, act in sde.blueprints_for(tid) if act == MANUFACTURING]
    if not bps:
        bps = sorted(bp for bp, act in sde.product_bps.get(tid, []) if act == MANUFACTURING)
    if not bps:
        raise SystemExit(f"Error: no blueprint found for '{name}'")
    return tid, bps[0]


def relic_quality(name):
    for i, q in enumerate(RELIC_ORDER):
        if name.lower().startswith(q.lower()):
            return i, q
    return len(RELIC_ORDER), None


def cmd_invention(args):
    sde = SDE(args.sde)
    product, t2bp = resolve_invention_target(sde, args.name)
    if product not in sde.types:
        raise SystemExit("Error: product type missing from SDE")
    inv_sources, probs, times, mats, skills = load_invention(sde)
    sources = list(inv_sources.get(t2bp, []))
    pub = [s for s in sources if sde.is_published(s[0])]
    if pub:
        sources = pub
    if not sources:
        raise SystemExit(f"Error: '{args.name}' cannot be invented")
    sources.sort(key=lambda s: (s[1] != INVENTION, s[0]))

    names = {s[0]: sde.types.get(s[0], {}).get("name", str(s[0])) for s in sources}
    tech = sde.tech_level(product)
    is_t3 = tech == "Tech III" or (
        tech != "Tech II" and any(relic_quality(names[s[0]])[1] for s in sources)
    )
    tech = "Tech III" if is_t3 else "Tech II"

    if is_t3:
        relics = [s for s in sources if relic_quality(names[s[0]])[1]] or sources
        relics.sort(key=lambda s: (relic_quality(names[s[0]])[0], names[s[0]].lower(), s[0]))
        ref = relics[0]
    else:
        ref = sources[0]
    ref_bp, ref_act = ref[0], ref[1]

    mat_list = mats.get((ref_bp, ref_act), [])
    dc_names = sorted(
        (sde.types.get(m, {}).get("name", str(m)) for m, _ in mat_list),
        key=lambda n: (n.lower(), n),
    )
    per_run = mat_list[0][1] if mat_list else 0
    skill_list = skills.get((ref_bp, ref_act), [])
    skill_names = sorted(
        (sde.types.get(s, {}).get("name", str(s)) for s, _ in skill_list),
        key=lambda n: (n.lower(), n),
    )
    level = args.skill
    n_enc = sum(1 for n in skill_names if "encryption" in n.lower())
    n_sci = len(skill_names) - n_enc
    # Float accumulation, one term per skill (matches reference rounding).
    skill_mult = 1.0
    for _ in range(n_sci):
        skill_mult += level / 30
    for _ in range(n_enc):
        skill_mult += level / 40
    minutes = math.ceil(times.get((ref_bp, ref_act), 0) / 60)

    def rows_for(base, base_runs):
        out = []
        for dname, pm, dr, dme, dte in DECRYPTORS:
            p = float(base) * skill_mult * (1 + pm / 100)
            p = max(0.0, min(1.0, p))
            out.append((dname, "%.2f" % (p * 100), base_runs + dr, 2 + dme, 4 + dte))
        return out[:1] + sorted(out[1:], key=lambda r: r[0].lower())

    cat, group = sde.category_group(product)
    lines = [
        f"ITEM: {sde.types[product]['name']} ({product})",
        f"Group: {cat} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {names[ref_bp]} ({ref_bp})")
    lines += [
        f"Datacores: {', '.join(dc_names)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]
    if is_t3:
        lines.append("| Invented From                | Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|------------------------------|---------------------------------|-------------|------|----|----|")
        for bp, act, runs in relics:
            q = relic_quality(names[bp])[1]
            if q:
                base, base_runs = RELIC_BASE[q]
            else:
                base, base_runs = probs.get((bp, act, t2bp), Fraction(0)), runs
            for d, p, r, me, te in rows_for(base, base_runs):
                lines.append(f"| {names[bp]:<29}| {d:<32}| {p:<12}| {r:<5}| {me:<3}| {te:<3}|")
    else:
        base = probs.get((ref_bp, ref_act, t2bp), Fraction(0))
        lines.append("| Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|---------------------------------|-------------|------|----|----|")
        for d, p, r, me, te in rows_for(base, ref[2]):
            lines.append(f"| {d:<32}| {p:<12}| {r:<5}| {me:<3}| {te:<3}|")
    print("\n".join(lines))


def load_config(path):
    with open(path, encoding="utf-8") as fh:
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
    return data


DECRYPTOR_MAP = {d[0].lower(): d for d in DECRYPTORS}


def _is_int(tok):
    try:
        int(tok)
        return True
    except ValueError:
        return False


def _parse_rest(rest):
    """Parse tokens after the item name. Returns dict or None."""
    if all(_is_int(t) for t in rest):
        nums = [int(t) for t in rest]
        if len(nums) == 0:
            return {"mode": "item", "runs": 1, "me": 0, "te": 0}
        if len(nums) == 1:
            return {"mode": "item", "runs": nums[0], "me": 0, "te": 0}
        if len(nums) == 3:
            return {"mode": "normal", "runs": nums[0], "me": nums[1], "te": nums[2]}
        return None
    if len(rest) < 2 or not _is_int(rest[0]):
        return None
    runs = int(rest[0])
    tail = rest[1:]
    # Find the decryptor (longest match first) followed by an optional relic.
    for n in range(len(tail), 0, -1):
        key = " ".join(tail[:n]).lower()
        if key in DECRYPTOR_MAP:
            relic = " ".join(tail[n:]) or None
            return {"mode": "re" if relic else "invention", "runs": runs,
                    "decryptor": DECRYPTOR_MAP[key], "relic": relic}
    return None


def parse_build_string(sde, text):
    tokens = text.split()
    jobs = 1
    if tokens and tokens[-1].lower().startswith("x") and _is_int(tokens[-1][1:]):
        jobs = int(tokens[-1][1:])
        tokens = tokens[:-1]
    for n in range(len(tokens), 0, -1):
        name = " ".join(tokens[:n])
        if name not in sde.name_to_id:
            continue
        parsed = _parse_rest(tokens[n:])
        if parsed is not None:
            parsed["name"] = name
            parsed["jobs"] = jobs
            return parsed
    raise SystemExit(f"Error: could not parse build string '{text}'")


def format_float(value):
    s = format(Decimal(value).normalize(), "f")
    if "." not in s:
        s += ".0"
    return s


def round2(frac):
    d = Decimal(frac.numerator) / Decimal(frac.denominator)
    return float(d.quantize(Decimal("0.01"), rounding="ROUND_HALF_UP"))


def invention_plan(sde, t2bp, parsed, skill_level, total_bps_needed_fn):
    """Return (bp runs, ME, TE, list of (typeID, qty) to buy)."""
    inv_sources, probs, times, mats, skills = load_invention(sde)
    sources = list(inv_sources.get(t2bp, []))
    pub = [s for s in sources if sde.is_published(s[0])]
    if pub:
        sources = pub
    if not sources:
        raise SystemExit(f"Error: '{parsed['name']}' cannot be invented")
    relic_name = parsed.get("relic")
    if relic_name:
        match = [s for s in sources if sde.types.get(s[0], {}).get("name", "").lower()
                 == relic_name.lower()]
        if not match:
            raise SystemExit(f"Error: relic '{relic_name}' cannot produce '{parsed['name']}'")
        src = match[0]
    else:
        sources.sort(key=lambda s: (s[1] != INVENTION,
                                    relic_quality(sde.types.get(s[0], {}).get("name", ""))[0],
                                    s[0]))
        src = sources[0]
    src_bp, src_act, base_runs = src
    q = relic_quality(sde.types.get(src_bp, {}).get("name", ""))[1]
    if q:
        base, base_runs = RELIC_BASE[q]
    else:
        base = probs.get((src_bp, src_act, t2bp), Fraction(0))
    skill_names = [sde.types.get(s, {}).get("name", "") for s, _ in skills.get((src_bp, src_act), [])]
    n_enc = sum(1 for n in skill_names if "encryption" in n.lower())
    n_sci = len(skill_names) - n_enc
    mult = 1.0
    for _ in range(n_sci):
        mult += skill_level / 30
    for _ in range(n_enc):
        mult += skill_level / 40
    dname, pm, dr, dme, dte = parsed["decryptor"]
    p = max(0.0, min(1.0, float(base) * mult * (1 + pm / 100)))
    bp_runs = max(1, base_runs + dr)
    bps_needed = total_bps_needed_fn(bp_runs)
    if p <= 0:
        raise SystemExit("Error: invention probability is zero")
    attempts = math.ceil(bps_needed / p - 1e-9) if bps_needed else 0
    buy = []
    for mid, mq in mats.get((src_bp, src_act), []):
        buy.append((mid, mq * attempts))
    if dname != "None":
        did = sde.name_to_id.get(dname)
        if did is not None:
            buy.append((did, attempts))
    if q or src_act == REVERSE_ENGINEERING or parsed.get("relic"):
        buy.append((src_bp, attempts))
    return bp_runs, 2 + dme, 4 + dte, buy


def cmd_plan(args):
    sde = SDE(args.sde)
    config = load_config(args.config)
    te_bonus = int(config.get("te_bonus", 0) or 0)
    skill_level = int(config.get("invention_skill", 5) or 5)
    parsed = parse_build_string(sde, args.build)
    runs, jobs = parsed["runs"], parsed["jobs"]
    if runs < 1 or jobs < 1:
        raise SystemExit("Error: runs and job count must be positive")
    product, bp, act = resolve(sde, parsed["name"])
    buy = {}
    inv_consumed = {}

    def add(tid, qty):
        if qty:
            buy[tid] = buy.get(tid, 0) + qty

    if parsed["mode"] in ("invention", "re"):
        if act != MANUFACTURING:
            product, bp = resolve_invention_target(sde, parsed["name"])
            act = MANUFACTURING

        def bps_needed(max_runs):
            if runs <= max_runs:
                return math.ceil(jobs / (max_runs // runs))
            return jobs * math.ceil(runs / max_runs)

        _, me, te, inv_buy = invention_plan(sde, bp, parsed, skill_level, bps_needed)
        for tid, qty in inv_buy:
            inv_consumed[tid] = inv_consumed.get(tid, 0) + qty
    else:
        me, te = parsed["me"], parsed["te"]

    limit = split_limit(config)
    comp_me, comp_te = component_defaults(config)
    build_all = bool(getattr(args, "build_all", False))
    demand = {}
    job_counts = {}
    leftovers = {}

    def add_job(bp_id, act_id, r, count, me_v, te_v):
        """Record `count` jobs of `r` runs and accumulate their material demand."""
        dpr = (Fraction(sde.times.get((bp_id, act_id), 0)) * (1 - Fraction(te_v, 100))
               * (1 - Fraction(te_bonus, 100)) / 86400)
        eff = Fraction(me_v, 100) if act_id == MANUFACTURING else Fraction(0)
        for sr, sc in split_runs(r, dpr, limit):
            key = (sde.types.get(bp_id, {}).get("name", str(bp_id)), sr, round2(sr * dpr))
            job_counts[key] = job_counts.get(key, 0) + sc * count
            for mid, mq in sde.materials.get((bp_id, act_id), []):
                per_job = math.ceil(max(Fraction(sr), mq * sr * (1 - eff)))
                demand[mid] = demand.get(mid, 0) + per_job * sc * count

    add_job(bp, act, runs, jobs, me, te)

    stock = read_stock_file(sde, getattr(args, "stocks", None))
    targets = read_stock_file(sde, getattr(args, "targets", None))
    target_build = {t for t in targets if sde.is_buildable(t)}
    produced = {}
    consumed = {}

    roots = [(product, bp, act)]
    for t in sorted(target_build):
        tbp, tact = sde.blueprints_for(t)[0]
        roots.append((t, tbp, tact))
    order = build_order_multi(sde, roots, product)
    if not build_all:
        order = [i for i in order if i in target_build]

    for item in order:
        cons = demand.pop(item, 0)
        if cons:
            consumed[item] = consumed.get(item, 0) + cons
        net = cons + targets.get(item, 0) - stock.get(item, 0)
        if net <= 0:
            continue
        cbp, cact = sde.blueprints_for(item)[0]
        out_qty = sde.bp_products[cbp][cact][1] or 1
        n_runs = math.ceil(Fraction(net, out_qty))
        produced[item] = produced.get(item, 0) + n_runs * out_qty
        inv = None
        if item in target_build and cact == MANUFACTURING:
            inv = target_invention(sde, item, cbp, n_runs, skill_level)
        if inv is not None:
            bp_runs, ime, ite, inv_buy = inv
            for tid, qty in inv_buy:
                inv_consumed[tid] = inv_consumed.get(tid, 0) + qty
            full, rem = divmod(n_runs, bp_runs)
            if full:
                add_job(cbp, cact, bp_runs, full, ime, ite)
            if rem:
                add_job(cbp, cact, rem, 1, ime, ite)
            continue
        if is_t1_capital(sde, item):
            cme, cte = 0, 0
        elif cact == MANUFACTURING:
            cme, cte = comp_me, comp_te
        else:
            cme, cte = 0, 0
        add_job(cbp, cact, n_runs, 1, cme, cte)

    # Remaining demand (and non-buildable targets) is satisfied from stock or bought.
    for tid, qty in inv_consumed.items():
        demand[tid] = demand.get(tid, 0) + qty
    for tid, qty in demand.items():
        consumed[tid] = consumed.get(tid, 0) + qty
    for tid in set(demand) | (set(targets) - target_build):
        need = demand.get(tid, 0) + targets.get(tid, 0) - stock.get(tid, 0)
        if need > 0:
            add(tid, need)

    os.makedirs(args.output, exist_ok=True)
    rows = []
    for tid in set(buy) | set(produced) | set(consumed) | set(stock):
        qty = buy.get(tid, 0)
        start_amt = stock.get(tid, 0)
        cons = consumed.get(tid, 0)
        end = start_amt + qty + produced.get(tid, 0) - cons
        if not qty and not end and not start_amt:
            continue
        if not qty and start_amt == end and not cons:
            continue
        t = sde.types.get(tid, {})
        name = t.get("name", str(tid))
        vol = sde.volume(tid) if tid in sde.types else Decimal(0)
        rows.append((name, qty, format_float(vol * qty), start_amt, end))
    rows.sort(key=lambda r: r[0])
    with open(os.path.join(args.output, "materials.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        for name, qty, vol, start_amt, end in rows:
            w.writerow([name, qty, vol, start_amt, end])
    job_rows = [(n, r, d, c) for (n, r, d), c in job_counts.items()]
    job_rows.sort(key=lambda r: (r[0], r[1], r[3], r[2]))
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for name, r, d, c in job_rows:
            w.writerow([name, r, d, c])


def read_stock_file(sde, path):
    """Parse lines of '{Item Name} {Quantity} [anything...]' into {typeID: qty}."""
    result = {}
    if not path:
        return result
    lower = {}
    for n, tid in sde.name_to_id.items():
        lower.setdefault(n.lower(), tid)
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            tokens = line.split()
            found = None
            for n in range(len(tokens) - 1, 0, -1):
                qtok = tokens[n].replace(",", "").replace("_", "")
                if not _is_int(qtok):
                    continue
                name = " ".join(tokens[:n])
                tid = sde.name_to_id.get(name)
                if tid is None:
                    tid = lower.get(name.lower())
                if tid is not None:
                    found = (tid, int(qtok))
                    break
            if found is None:
                raise SystemExit(f"Error: could not parse stock line '{line}'")
            tid, qty = found
            if qty > 0:
                result[tid] = result.get(tid, 0) + qty
    return result


def target_invention(sde, item, t2bp, n_runs, skill_level):
    """Invention plan (no decryptor) for an inventable target, or None."""
    if sde.tech_level(item) not in ("Tech II", "Tech III"):
        return None
    inv_sources = load_invention(sde)[0]
    if not inv_sources.get(t2bp):
        return None
    parsed = {"name": sde.types[item]["name"], "decryptor": DECRYPTORS[0], "relic": None}
    return invention_plan(sde, t2bp, parsed, skill_level,
                          lambda max_runs: math.ceil(Fraction(n_runs, max_runs)))


def build_order_multi(sde, roots, root_product):
    """Buildable items reachable from all roots (targets included), consumers first."""
    def children(item_bp, item_act):
        return [m for m, _ in sde.materials.get((item_bp, item_act), []) if sde.is_buildable(m)]

    order = []
    state = {}
    for rp, rbp, ract in roots:
        if rp in state:
            continue
        state[rp] = 1
        stack = [(rp, iter(children(rbp, ract)))]
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                state[node] = 2
                order.append(node)
                continue
            if nxt in state:
                continue
            state[nxt] = 1
            cbp, cact = sde.blueprints_for(nxt)[0]
            stack.append((nxt, iter(children(cbp, cact))))
    order.reverse()
    return [i for i in order if i != root_product]


def _to_fraction(value, default):
    if value is None or str(value).strip() in ("", "None"):
        return Fraction(default)
    try:
        return Fraction(str(value).strip())
    except (ValueError, ZeroDivisionError):
        try:
            return Fraction(float(value))
        except (TypeError, ValueError):
            return Fraction(default)


def split_limit(config):
    return min(Fraction(30), _to_fraction(config.get("split_days"), 3))


def component_defaults(config):
    d = config.get("component_bpo_defaults") or {}
    if not isinstance(d, dict):
        d = {}

    def get(key, default, hi):
        v = d.get(key)
        try:
            v = int(v) if v is not None and str(v).strip() not in ("", "None") else default
        except (TypeError, ValueError):
            v = default
        return max(0, min(hi, v))

    return get("me", 10, 10), get("te", 20, 20)


def split_runs(n, dpr, limit):
    """Split a job of `n` runs into [(runs, count), ...] so none reach the limit."""
    if n <= 1 or dpr <= 0 or n * dpr < limit:
        return [(n, 1)]
    max_runs = max(1, math.ceil(limit / dpr) - 1)
    t = math.ceil(Fraction(n, max_runs))
    b, x = divmod(n, t)
    if b + 1 == max_runs and x > Fraction(t, 2) and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = divmod(n, t)
    out = []
    if x:
        out.append((b + 1, x))
    if t - x and b:
        out.append((b, t - x))
    return out


CAPITAL_GROUPS = {
    "Capital Industrial Ship", "Carrier", "Dreadnought", "Lancer Dreadnought",
    "Force Auxiliary", "Freighter", "Jump Freighter", "Supercarrier", "Titan",
}


def is_t1_capital(sde, tid):
    if tid not in sde.types:
        return False
    cat, group = sde.category_group(tid)
    if cat != "Ship" or sde.tech_level(tid) != "Tech I":
        return False
    return group in CAPITAL_GROUPS or "Capital Ships" in sde.market_path(tid)


def build_order(sde, root_bp, root_act, root_product):
    """Buildable components reachable from the root, consumers before producers."""
    def children(item_bp, item_act):
        return [m for m, _ in sde.materials.get((item_bp, item_act), []) if sde.is_buildable(m)]

    order = []
    state = {root_product: 1}
    stack = [(root_product, iter(children(root_bp, root_act)))]
    while stack:
        node, it = stack[-1]
        nxt = next(it, None)
        if nxt is None:
            stack.pop()
            state[node] = 2
            if node != root_product:
                order.append(node)
            continue
        if nxt in state:
            continue
        state[nxt] = 1
        cbp, cact = sde.blueprints_for(nxt)[0]
        stack.append((nxt, iter(children(cbp, cact))))
    order.reverse()
    return order


def _int_range(lo, hi, even=False):
    def conv(value):
        try:
            v = int(value)
        except (TypeError, ValueError):
            raise argparse.ArgumentTypeError(f"invalid integer value: {value!r}")
        if v < lo or v > hi:
            raise argparse.ArgumentTypeError(f"value must be in range [{lo},{hi}]")
        if even and v % 2:
            raise argparse.ArgumentTypeError("value must be an even integer")
        return v

    return conv


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show recipe for a product or blueprint")
    p.add_argument("name", nargs="+")
    p.add_argument("--sde", required=True)
    p.add_argument("--material-efficiency", "-me", dest="material_efficiency",
                   type=_int_range(0, 10), default=0)
    p.add_argument("--time-efficiency", "-te", dest="time_efficiency",
                   type=_int_range(0, 20, even=True), default=0)
    p.add_argument("--display-waste", "-waste", dest="display_waste", action="store_true")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", nargs="+")
    p.add_argument("--sde", required=True)
    p.add_argument("--skill", type=int, default=5, choices=range(1, 6))
    p = sub.add_parser("plan", help="Create a build plan")
    p.add_argument("build", nargs="+")
    p.add_argument("--config", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--build-all", dest="build_all", action="store_true")
    p.add_argument("--stocks", default=None)
    p.add_argument("--targets", default=None)
    args = parser.parse_args(argv)
    if args.command == "plan":
        args.build = " ".join(args.build)
        cmd_plan(args)
        return 0
    if args.command == "invention":
        args.name = " ".join(args.name)
        cmd_invention(args)
        return 0
    if args.command == "recipe":
        args.name = " ".join(args.name)
        cmd_recipe(args)
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
