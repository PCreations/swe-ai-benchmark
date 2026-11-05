#!/usr/bin/env python3
"""EVE Online industry planning CLI based on the Static Data Export (SDE)."""

import argparse
import bz2
import csv
import math
import os
import re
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


def _load_config(path):
    import yaml  # type: ignore

    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    comp = data.get("component_bpo_defaults") or {}
    return {
        "te_bonus": int(data.get("te_bonus", 0) or 0),
        "invention_skill": int(data.get("invention_skill", 5) or 5),
        "split_days": float(3.0 if data.get("split_days") is None else data.get("split_days")),
        "component_bpo_defaults": {
            "me": int(comp.get("me", 10) if comp.get("me") is not None else 10),
            "te": int(comp.get("te", 20) if comp.get("te") is not None else 20),
        },
    }


def _match_decryptor(text):
    low = text.strip().lower()
    for d in DECRYPTORS:
        n = d[0].lower()
        if low == n or (n.endswith(" decryptor") and low == n[: -len(" decryptor")]):
            return d
    return None


def parse_build_string(sde, text):
    tokens = text.split()
    jobs = 1
    if tokens and re.fullmatch(r"[xX]\d+", tokens[-1]):
        jobs = int(tokens[-1][1:])
        tokens = tokens[:-1]
    if not tokens:
        raise ValueError("Empty build string")
    candidates = []
    for i in range(len(tokens), 0, -1):
        name = " ".join(tokens[:i])
        if name in sde.name_to_id:
            candidates.append((name, tokens[i:]))
    if not candidates:
        raise LookupError("Unknown item in build string: %r" % text)
    errors = []
    for name, rest in candidates:
        try:
            return _parse_rest(name, rest, jobs)
        except (ValueError, LookupError) as exc:
            errors.append(exc)
    raise errors[0]


def _parse_rest(name, rest, jobs):
    spec = {"name": name, "jobs": jobs, "runs": 1, "me": 0, "te": 0, "mode": "item"}
    if not rest:
        return spec
    if not re.fullmatch(r"\d+", rest[0]):
        raise ValueError("Expected runs per job")
    spec["runs"] = int(rest[0])
    rest = rest[1:]
    if not rest:
        return spec
    if len(rest) == 2 and all(re.fullmatch(r"\d+", t) for t in rest):
        spec.update(mode="normal", me=int(rest[0]), te=int(rest[1]))
        return spec
    # Invention / reverse engineering: decryptor first, optional relic after.
    for i in range(len(rest), 0, -1):
        dec = _match_decryptor(" ".join(rest[:i]))
        if dec is not None:
            relic = " ".join(rest[i:]) or None
            spec.update(mode="invention", decryptor=dec, relic=relic)
            return spec
    raise ValueError("Unknown decryptor in build string")


def _product_and_bp(sde, name):
    tid = sde.name_to_id[name]
    if tid in sde.bp_products:
        acts = sde.bp_products[tid]
        act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
        prod, qty = acts[act][0]
        return prod, tid, act, qty
    srcs = sde.sources_for(tid)
    if not srcs:
        raise LookupError("No recipe found for: %r" % name)
    inv = [s for s in srcs if s[0] in sde.invention_sources]
    bp, act, qty = (inv or srcs)[0]
    return tid, bp, act, qty


def _invention_plan(sde, bp, spec, skill):
    """Return (max_runs, probability, [(material_id, qty_per_attempt)], me, te)."""
    sources = sde.invention_sources.get(bp, [])
    pub = [s for s in sources if sde.is_published(s[0])]
    sources = sorted(pub or sources, key=lambda s: (s[1] != INVENTION, s[0]))
    if not sources:
        raise LookupError("Item cannot be invented")
    dname, mult, druns, dme, dte = spec["decryptor"]
    relic = spec.get("relic")
    chosen = None
    relic_info = None
    if relic:
        rl = relic.lower()
        for src, act, runs in sources:
            if sde.types.get(src, {}).get("name", "").lower() == rl:
                chosen = (src, act, runs)
                break
        if chosen is None:
            for src, act, runs in sources:
                if sde.types.get(src, {}).get("name", "").lower().startswith(rl):
                    chosen = (src, act, runs)
                    break
        if chosen is None:
            raise LookupError("Unknown relic: %r" % relic)
        sname = sde.types[chosen[0]]["name"]
        for prefix, rbase, rruns in RELICS:
            if sname.startswith(prefix):
                relic_info = (rbase, rruns)
                break
    else:
        chosen = sources[0]
    src, act, base_runs = chosen
    skill_ids = sde.skills.get((src, act), [])
    skill_names = {sde.types[s]["name"] if s in sde.types else str(s) for s, _ in skill_ids}
    n_enc = sum(1 for n in skill_names if "Encryption Methods" in n)
    n_sci = len(skill_names) - n_enc
    encryption = skill if n_enc else 0
    if relic_info is not None:
        base_p, base_runs = relic_info
    else:
        base_p = sde.probabilities.get((src, act, bp), 0.0)
    p = _chance(base_p, [skill] * n_sci, encryption, mult)
    mats = list(sde.materials.get((src, act), []))
    if dname != "None":
        did = sde.name_to_id.get(dname)
        if did is not None:
            mats.append((did, 1))
    if relic_info is not None:
        mats.append((src, 1))
    return base_runs + druns, p, mats, BASE_ME + dme, BASE_TE + dte


def _fmt_float(value):
    return repr(round(float(value), 2))


CAPITAL_GROUPS = {
    "Carrier", "Dreadnought", "Force Auxiliary", "Supercarrier", "Titan",
    "Capital Industrial Ship", "Freighter",
}


def _is_t1_capital(sde, tid):
    category, group = sde.group_line(tid)
    return (category == "Ship" and group in CAPITAL_GROUPS
            and sde.tech_level(tid) == "Tech I")


def _job_materials(sde, bp, act, runs, me):
    eff = me if act == MANUFACTURING else 0
    out = []
    for mid, base in sde.materials.get((bp, act), []):
        raw = Fraction(base) * runs * (100 - eff) / 100
        out.append((mid, max(runs, int(math.ceil(raw)))))
    return out


def _job_seconds(sde, bp, act, runs, te, te_bonus):
    seconds = Fraction(sde.activity_time.get((bp, act), 0)) * runs
    if act == MANUFACTURING:
        seconds = seconds * (100 - te) / 100
    return seconds * (100 - te_bonus) / 100


def split_runs(n, per_run_seconds, split_days):
    """Split n runs into [(runs, count)] so no job reaches the day threshold."""
    limit = Fraction(split_days) * 86400
    if n <= 1 or per_run_seconds <= 0 or per_run_seconds * n < limit:
        return [(n, 1)]
    # Largest number of runs strictly below the threshold.
    max_runs = int(math.ceil(limit / per_run_seconds)) - 1
    if max_runs < 1:
        max_runs = 1
    t = -(-n // max_runs)
    b, x = n // t, n % t
    if b + 1 == max_runs and x > t / 2 and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = n // t, n % t
    result = []
    if x:
        result.append((b + 1, x))
    if t - x and b > 0:
        result.append((b, t - x))
    return result


def _build_order(sde, root_bp, root_act, extra_roots=()):
    """Return buildable intermediate product ids ordered so consumers come first."""
    depth = {}
    recipes = {}

    def recipe(tid):
        if tid not in recipes:
            srcs = [s for s in sde.sources_for(tid) if sde.is_published(s[0])]
            recipes[tid] = srcs[0] if srcs else None
        return recipes[tid]

    for tid in extra_roots:
        r = recipe(tid)
        if r is None:
            continue
        if depth.get(tid, -1) < 1:
            depth[tid] = 1
    order_roots = [t for t in extra_roots if recipes.get(t) is not None]

    def visit(bp, act, d, stack):
        for mid, _ in sde.materials.get((bp, act), []):
            r = recipe(mid)
            if r is None or mid in stack:
                continue
            if depth.get(mid, -1) >= d + 1:
                continue
            depth[mid] = d + 1
            stack.add(mid)
            visit(r[0], r[1], d + 1, stack)
            stack.discard(mid)

    visit(root_bp, root_act, 0, set())
    for tid in order_roots:
        r = recipes[tid]
        visit(r[0], r[1], depth[tid], {tid})
    order = sorted(depth, key=lambda t: (depth[t], t))
    return order, recipes


def _parse_stock_file(sde, path):
    """Parse lines of '{Item Name} {Quantity} ...' into {type_id: qty}."""
    result = {}
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            tokens = line.split()
            found = None
            for i in range(len(tokens) - 1, 0, -1):
                qty_tok = tokens[i].replace(",", "")
                if not re.fullmatch(r"\d+", qty_tok):
                    continue
                name = " ".join(tokens[:i])
                if name in sde.name_to_id:
                    found = (name, int(qty_tok))
                    break
            if found is None:
                for i in range(1, len(tokens)):
                    qty_tok = tokens[i].replace(",", "")
                    if re.fullmatch(r"\d+", qty_tok):
                        name = " ".join(tokens[:i])
                        raise LookupError("Unknown item %r on line %d of %s" % (name, lineno, path))
                raise ValueError("Invalid line %d of %s: %r" % (lineno, path, line))
            tid = sde.name_to_id[found[0]]
            result[tid] = result.get(tid, 0) + found[1]
    return result


def cmd_plan(args):
    sde = SDE(args.sde)
    config = _load_config(args.config)
    try:
        spec = parse_build_string(sde, args.build)
        product, bp, act, _ = _product_and_bp(sde, spec["name"])
        stocks = _parse_stock_file(sde, args.stocks) if getattr(args, "stocks", None) else {}
        targets = _parse_stock_file(sde, args.targets) if getattr(args, "targets", None) else {}
    except (LookupError, ValueError, OSError) as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1

    build_all = getattr(args, "build_all", False)
    te_bonus = config["te_bonus"]
    skill = config["invention_skill"]
    comp = config["component_bpo_defaults"]
    split_days = min(30.0, config["split_days"])
    runs, jobs = spec["runs"], spec["jobs"]
    me, te = spec["me"], spec["te"]

    avail = dict(stocks)
    buy = {}
    touched = set()
    job_rows = []

    def take_raw(mid, q):
        """Consume a material from stock, buying whatever is missing."""
        if q <= 0:
            return
        touched.add(mid)
        have = avail.get(mid, 0)
        used = min(have, q)
        avail[mid] = have - used
        if q - used:
            buy[mid] = buy.get(mid, 0) + (q - used)

    def bp_name(b):
        return sde.types[b]["name"] if b in sde.types else str(b)

    def invention_for(item_bp, n_runs, inv_spec):
        """Buy invention inputs for n_runs; return (me, te) of invented BPC."""
        max_runs, p, inv_mats, i_me, i_te = _invention_plan(sde, item_bp, inv_spec, skill)
        if p <= 0 or max_runs <= 0:
            raise ValueError("invention is impossible")
        expected = Fraction(n_runs) / (Fraction(p) * max_runs)
        attempts = int(math.ceil(expected - Fraction(1, 10**9)))
        for mid, q in inv_mats:
            take_raw(mid, q * attempts)
        return i_me, i_te

    def is_inventable(tid):
        try:
            _, ibp, _, _ = _product_and_bp(sde, sde.types[tid]["name"])
        except LookupError:
            return None
        if ibp in sde.invention_sources and any(
                sde.is_published(s[0]) for s in sde.invention_sources[ibp]):
            return ibp
        return None

    no_decryptor = {"decryptor": DECRYPTORS[0], "relic": None}

    try:
        if spec["mode"] == "invention":
            me, te = invention_for(bp, runs * jobs, spec)

        if not build_all:
            for mid, q in _job_materials(sde, bp, act, runs, me):
                take_raw(mid, q * jobs)
            seconds = Fraction(sde.activity_time.get((bp, act), 0)) * runs
            seconds = seconds * (100 - te) / 100 * (100 - te_bonus) / 100
            job_rows.append((bp_name(bp), runs, _fmt_float(float(seconds) / 86400.0), jobs))
            # Stock targets: build buildable items (one level), buy the rest.
            def target_srcs(tid):
                return [s for s in sde.sources_for(tid) if sde.is_published(s[0])]

            # Buildable targets first so their inputs are drawn before raw
            # material targets are topped up.
            for tid in sorted(targets, key=lambda t: (not target_srcs(t), t)):
                deficit = targets[tid] - avail.get(tid, 0)
                if deficit <= 0:
                    continue
                touched.add(tid)
                srcs = target_srcs(tid)
                if not srcs:
                    buy[tid] = buy.get(tid, 0) + deficit
                    avail[tid] = avail.get(tid, 0) + deficit
                    continue
                tbp, tact, out_qty = srcs[0]
                out_qty = out_qty or 1
                n = -(-deficit // out_qty)
                inv_bp = is_inventable(tid)
                if inv_bp is not None:
                    tbp, tact = inv_bp, MANUFACTURING
                    t_me, t_te = invention_for(inv_bp, n, no_decryptor)
                elif _is_t1_capital(sde, tid):
                    t_me, t_te = 0, 0
                else:
                    t_me, t_te = comp["me"], comp["te"]
                per_run = _job_seconds(sde, tbp, tact, 1, t_te, te_bonus)
                for r, c in split_runs(n, per_run, split_days):
                    secs = _job_seconds(sde, tbp, tact, r, t_te, te_bonus)
                    job_rows.append((bp_name(tbp), r, _fmt_float(float(secs) / 86400.0), c))
                    for mid, q in _job_materials(sde, tbp, tact, r, t_me):
                        take_raw(mid, q * c)
                avail[tid] = avail.get(tid, 0) + n * out_qty
        else:
            order, recipes = _build_order(sde, bp, act, sorted(targets))
            demand = {}

            def consume(mats, count):
                for mid, q in mats:
                    q = q * count
                    if recipes.get(mid) is None:
                        take_raw(mid, q)
                        continue
                    touched.add(mid)
                    have = avail.get(mid, 0)
                    used = min(have, q)
                    avail[mid] = have - used
                    if q - used:
                        demand[mid] = demand.get(mid, 0) + (q - used)

            def emit(b, a, n, count, j_me, j_te):
                per_run = _job_seconds(sde, b, a, 1, j_te, te_bonus)
                for r, c in split_runs(n, per_run, split_days):
                    secs = _job_seconds(sde, b, a, r, j_te, te_bonus)
                    job_rows.append((bp_name(b), r, _fmt_float(float(secs) / 86400.0), c * count))
                    consume(_job_materials(sde, b, a, r, j_me), c * count)

            emit(bp, act, runs, jobs, me, te)
            for tid in order:
                need = demand.get(tid, 0)
                if tid in targets:
                    need += max(0, targets[tid] - avail.get(tid, 0))
                if need <= 0:
                    continue
                cbp, cact, out_qty = recipes[tid]
                out_qty = out_qty or 1
                n = -(-need // out_qty)
                inv_bp = is_inventable(tid) if tid in targets else None
                if inv_bp is not None:
                    cbp, cact = inv_bp, MANUFACTURING
                    c_me, c_te = invention_for(inv_bp, n, no_decryptor)
                elif _is_t1_capital(sde, tid):
                    c_me, c_te = 0, 0
                else:
                    c_me, c_te = comp["me"], comp["te"]
                touched.add(tid)
                emit(cbp, cact, n, 1, c_me, c_te)
                avail[tid] = avail.get(tid, 0) + n * out_qty - demand.get(tid, 0)
            # Non-buildable stock targets are bought.
            for tid in sorted(targets):
                if recipes.get(tid) is not None:
                    continue
                deficit = targets[tid] - avail.get(tid, 0)
                if deficit > 0:
                    touched.add(tid)
                    buy[tid] = buy.get(tid, 0) + deficit
                    avail[tid] = avail.get(tid, 0) + deficit
    except (LookupError, ValueError) as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1

    os.makedirs(args.output, exist_ok=True)
    rows = []
    for mid in touched | set(buy):
        qty = buy.get(mid, 0)
        start = stocks.get(mid, 0)
        end = avail.get(mid, 0)
        if qty <= 0 and start == 0 and end == 0:
            continue
        name = sde.types[mid]["name"] if mid in sde.types else str(mid)
        try:
            vol = Decimal(sde.volume(mid))
        except (InvalidOperation, KeyError):
            vol = Decimal(0)
        rows.append((name, qty, _fmt_float(vol * qty), start, end))
    rows.sort(key=lambda r: r[0])
    with open(os.path.join(args.output, "materials.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        w.writerows(rows)

    merged = {}
    for name, r, days, c in job_rows:
        merged[(name, r, days)] = merged.get((name, r, days), 0) + c
    job_rows = [(k[0], k[1], k[2], c) for k, c in merged.items()]
    job_rows.sort(key=lambda r: (r[0], r[1], r[3], float(r[2])))
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        w.writerows(job_rows)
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
    p = sub.add_parser("plan", help="Create a build plan")
    p.add_argument("build", nargs="+", help="Build string")
    p.add_argument("--config", required=True, help="YAML build config")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--output", required=True, help="Output directory")
    p.add_argument("--build-all", dest="build_all", action="store_true",
                   help="Build all buildable components in the tree")
    p.add_argument("--stocks", default=None, help="File listing items currently on hand")
    p.add_argument("--targets", default=None, help="File listing stock levels to maintain")
    args = parser.parse_args(argv)
    if args.command == "plan":
        args.build = " ".join(args.build)
        return cmd_plan(args)
    if args.command not in ("recipe", "invention"):
        parser.print_help()
        return 2
    args.name = " ".join(args.name)
    if args.command == "invention":
        return cmd_invention(args)
    return cmd_recipe(args)


if __name__ == "__main__":
    sys.exit(main())
