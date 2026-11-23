#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export."""
import argparse
import bz2
import csv
import io
import math
import os
import sys
from decimal import Decimal, InvalidOperation

MANUFACTURING = 1
REACTIONS = 11
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (REVERSE_ENGINEERING, INVENTION)
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {"Tech I", "Tech II", "Tech III"}


def read_csv(sde, name):
    path = os.path.join(sde, name)
    with bz2.open(path, "rb") as fh:
        text = fh.read().decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def optional_csv(sde, name):
    if not os.path.exists(os.path.join(sde, name)):
        return []
    return read_csv(sde, name)


def read_simple_yaml(path):
    """Parse a flat `key: value` YAML mapping (the ship volume file)."""
    result = {}
    if not os.path.exists(path):
        return result
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            key, _, value = line.rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            try:
                result[key] = float(value)
            except ValueError:
                continue
    return result


def to_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(row["typeID"])
            if tid is None:
                continue
            row["published"] = row.get("published", "0").strip() == "1"
            self.types[tid] = row
            if row["published"]:
                self.name_to_id.setdefault(row["typeName"], tid)
        self.groups = {to_int(r["groupID"]): r
                       for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {to_int(r["categoryID"]): r
                           for r in read_csv(path, "invCategories.csv.bz2")}
        self.market_groups = {to_int(r["marketGroupID"]): r
                              for r in read_csv(path, "invMarketGroups.csv.bz2")}
        meta_group_names = {to_int(r["metaGroupID"]): r["metaGroupName"]
                            for r in read_csv(path, "invMetaGroups.csv.bz2")}
        self.meta = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta[to_int(r["typeID"])] = meta_group_names.get(
                to_int(r["metaGroupID"]))

        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(to_int(r["typeID"]), to_int(r["activityID"]))] = \
                to_int(r["time"], 0)

        # blueprint -> list of (activity, product, qty); product -> blueprints
        self.bp_products = {}
        self.product_bps = {}
        # invented blueprint -> list of (source blueprint/relic, activity, runs)
        self.invention_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(r["activityID"])
            if act in INVENTION_ACTIVITIES:
                src = to_int(r["typeID"])
                out = to_int(r["productTypeID"])
                if self.is_published(src) and self.is_published(out):
                    self.invention_sources.setdefault(out, []).append(
                        (src, act, to_int(r["quantity"], 1)))
                continue
            if act not in BUILD_ACTIVITIES:
                continue
            bp = to_int(r["typeID"])
            prod = to_int(r["productTypeID"])
            qty = to_int(r["quantity"], 1)
            if not (self.is_published(bp) and self.is_published(prod)):
                continue
            self.bp_products.setdefault(bp, []).append((act, prod, qty))
            self.product_bps.setdefault(prod, []).append((act, bp, qty))

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            key = (to_int(r["typeID"]), to_int(r["activityID"]))
            self.materials.setdefault(key, []).append(
                (to_int(r["materialTypeID"]), to_int(r["quantity"], 0)))

        self.probabilities = {}
        for r in optional_csv(path, "industryActivityProbabilities.csv.bz2"):
            key = (to_int(r["typeID"]), to_int(r["activityID"]),
                   to_int(r["productTypeID"]))
            try:
                self.probabilities[key] = float(r["probability"])
            except (TypeError, ValueError):
                continue

        self.skills = {}
        for r in optional_csv(path, "industryActivitySkills.csv.bz2"):
            key = (to_int(r["typeID"]), to_int(r["activityID"]))
            self.skills.setdefault(key, []).append(to_int(r["skillID"]))

        self.ship_volumes = read_simple_yaml(os.path.join(path, "ship_volumes.yaml"))

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def is_buildable(self, tid):
        return tid in self.product_bps

    def group_of(self, tid):
        return self.groups.get(to_int(self.types[tid]["groupID"]), {})

    def category_of(self, tid):
        return self.categories.get(to_int(self.group_of(tid).get("categoryID")), {})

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
        name = self.meta.get(tid)
        return name if name in TECH_LEVELS else "Tech I"

    def volume_str(self, tid):
        if self.category_of(tid).get("categoryName") == "Ship":
            gname = self.group_of(tid).get("groupName")
            if gname in self.ship_volumes:
                return f"{self.ship_volumes[gname]:.2f}"
        raw = self.types[tid].get("volume", "0")
        try:
            d = Decimal(raw)
        except InvalidOperation:
            return raw
        text = format(d, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity, qty) or None."""
        tid = self.name_to_id.get(name)
        if tid is None:
            return None
        if tid in self.bp_products:
            act, prod, qty = sorted(self.bp_products[tid])[0]
            return prod, tid, act, qty
        if tid in self.product_bps:
            act, bp, qty = sorted(self.product_bps[tid])[0]
            return tid, bp, act, qty
        return None


MAX_ME = 10


def material_amount(per_run, me, runs=1):
    """max(runs, ceil(per_run * (1 - ME/100) * runs)) using exact arithmetic.

    Every run needs at least one unit of each material."""
    return max(runs, -(-(per_run * (100 - me) * runs) // 100))


def format_recipe(sde, product, bp, activity, qty, me=0, te=0,
                  show_waste=False):
    group = sde.group_of(product)
    cat = sde.category_of(product)
    seconds = sde.activity_time.get((bp, activity), 0)
    if activity != MANUFACTURING:
        me = 0  # ME applies to manufacturing only; TE applies to all jobs
    # seconds * (1 - TE/100), then rounded up to whole minutes
    minutes = -(-(seconds * (100 - te)) // 6000)
    rows = []
    for mat, mqty in sde.materials.get((bp, activity), []):
        mname = sde.types.get(mat, {}).get("typeName", str(mat))
        amount = material_amount(mqty, me)
        if activity == MANUFACTURING:
            waste = amount - material_amount(mqty, MAX_ME)
        else:
            waste = 0
        rows.append((mname, amount, waste,
                     "Yes" if sde.is_buildable(mat) else "No"))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))
    lines = [
        f"ITEM: {sde.types[product]['typeName']} ({product})",
        f"Group: {cat.get('categoryName', '')} > {group.get('groupName', '')}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {sde.volume_str(product)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[activity]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    if show_waste:
        lines += ["| Item | Quantity | Waste | Buildable |",
                  "|:-:|:---:|:---:|---:|"]
        for mname, amount, waste, buildable in rows:
            lines.append(f"| {mname} | {amount} | {waste} | {buildable} |")
    else:
        lines += ["| Item | Quantity | Buildable |", "|:-:|:---:|---:|"]
        for mname, amount, _waste, buildable in rows:
            lines.append(f"| {mname} | {amount} | {buildable} |")
    return "\n".join(lines)


def cmd_recipe(args):
    if not os.path.isdir(args.sde):
        print(f"Error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"Error: no buildable item or blueprint named '{args.name}'",
              file=sys.stderr)
        return 1
    print(format_recipe(sde, *resolved, me=args.material_efficiency,
                        te=args.time_efficiency, show_waste=args.display_waste))
    return 0


# name -> (probability multiplier %, runs, ME, TE); listed in output order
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
# relic quality prefix -> (sort rank, base chance, base runs)
RELIC_QUALITIES = {
    "Intact": (0, 0.26, 20),
    "Malfunctioning": (1, 0.21, 10),
    "Wrecked": (2, 0.14, 3),
}
BASE_ME = 2
BASE_TE = 4


def name_key(name):
    return (name.lower(), name)


def type_name(sde, tid):
    return sde.types.get(tid, {}).get("typeName", str(tid))


def relic_quality(name):
    first = name.split(" ", 1)[0]
    return first if first in RELIC_QUALITIES else None


def format_probability(p):
    p = min(1.0, max(0.0, p))
    # Plain float formatting, matching the reference examples exactly.
    return f"{p * 100:.2f}"


def chance(base, skill_ids, sde, level, multiplier):
    # Each science skill contributes level/30 and the encryption skill
    # level/40; terms are accumulated one by one (this order reproduces the
    # reference two-decimal values exactly).
    factor = 1.0
    encryption = 0
    for sid in skill_ids:
        if "Encryption Methods" in type_name(sde, sid):
            encryption += 1
        else:
            factor += level / 30
    for _ in range(encryption):
        factor += level / 40
    return base * factor * (1 + multiplier / 100)


def format_invention(sde, product, bp, level):
    sources = sorted(sde.invention_sources[bp], key=lambda s: (s[1] != INVENTION, s[0]))
    tech = sde.tech_level(product)
    is_t3 = tech == "Tech III" or (tech != "Tech II" and all(
        s[1] == REVERSE_ENGINEERING for s in sources))
    tech = "Tech III" if is_t3 else "Tech II"
    if is_t3:
        relics = [s for s in sources if relic_quality(type_name(sde, s[0]))] or sources
        relics.sort(key=lambda s: (
            RELIC_QUALITIES.get(relic_quality(type_name(sde, s[0])), (9,))[0],
            name_key(type_name(sde, s[0])), s[0]))
        ref = relics[0]
    else:
        ref = sources[0]
    src, act, _ = ref

    mats = sde.materials.get((src, act), [])
    datacores = sorted({type_name(sde, m) for m, _ in mats}, key=name_key)
    per_run = mats[0][1] if mats else 0
    skill_ids = sde.skills.get((src, act), [])
    skills = sorted({type_name(sde, s) for s in skill_ids}, key=name_key)
    minutes = math.ceil(sde.activity_time.get((src, act), 0) / 60)

    group = sde.group_of(product)
    cat = sde.category_of(product)
    lines = [
        f"ITEM: {sde.types[product]['typeName']} ({product})",
        f"Group: {cat.get('categoryName', '')} > {group.get('groupName', '')}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {type_name(sde, src)} ({src})")
    lines += [
        f"Datacores: {', '.join(datacores)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skills)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]

    def cells(base, runs):
        out = []
        for name, mult, druns, dme, dte in DECRYPTORS:
            prob = format_probability(chance(base, skill_ids, sde, level, mult))
            out.append((name, prob, str(runs + druns), str(BASE_ME + dme),
                        str(BASE_TE + dte)))
        return out

    if is_t3:
        lines.append("| Invented From                | Decryptor                       "
                     "| Probability | Runs | ME | TE |")
        lines.append("|------------------------------|---------------------------------"
                     "|-------------|------|----|----|")
        for rsrc, ract, rruns in relics:
            rname = type_name(sde, rsrc)
            quality = RELIC_QUALITIES.get(relic_quality(rname))
            if quality:
                base, runs = quality[1], quality[2]
            else:
                base = sde.probabilities.get((rsrc, ract, bp), 0.0)
                runs = rruns
            for row in cells(base, runs):
                lines.append(f"| {rname:<28} | {row[0]:<32}| {row[1]:<11} "
                             f"| {row[2]:<4} | {row[3]:<2} | {row[4]:<2} |")
    else:
        lines.append("| Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|---------------------------------|-------------|------|----|----|")
        base = sde.probabilities.get((src, act, bp), 0.0)
        for row in cells(base, ref[2]):
            lines.append(f"| {row[0]:<32}| {row[1]:<11} | {row[2]:<4} "
                         f"| {row[3]:<2} | {row[4]:<2} |")
    return "\n".join(lines)


def cmd_invention(args):
    if not os.path.isdir(args.sde):
        print(f"Error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"Error: no item or blueprint named '{args.name}'", file=sys.stderr)
        return 1
    product, bp = resolved[0], resolved[1]
    if bp not in sde.invention_sources:
        # the product may be built from several blueprints; find an invented one
        for _act, other_bp, _qty in sorted(sde.product_bps.get(product, [])):
            if other_bp in sde.invention_sources:
                bp = other_bp
                break
        else:
            print(f"Error: '{args.name}' cannot be invented or reverse engineered",
                  file=sys.stderr)
            return 1
    print(format_invention(sde, product, bp, args.skill))
    return 0


DECRYPTOR_INFO = {d[0]: d[1:] for d in DECRYPTORS}
EPS = 1e-9


class PlanError(Exception):
    pass


def is_int(token):
    return token.isdigit()


def find_invented_bp(sde, product, bp):
    if bp in sde.invention_sources:
        return bp
    for _act, other_bp, _qty in sorted(sde.product_bps.get(product, [])):
        if other_bp in sde.invention_sources:
            return other_bp
    return None


def interpret_rest(sde, rest):
    """Interpret the tokens after the item name; return a spec dict or None."""
    if not rest:
        return {"kind": "item", "runs": 1}
    if not is_int(rest[0]):
        return None
    runs = int(rest[0])
    tail = rest[1:]
    if not tail:
        return {"kind": "item", "runs": runs}
    if len(tail) == 2 and all(is_int(t) for t in tail):
        return {"kind": "normal", "runs": runs, "me": int(tail[0]),
                "te": int(tail[1])}
    joined = " ".join(tail)
    if joined in DECRYPTOR_INFO:
        return {"kind": "invention", "runs": runs, "decryptor": joined}
    for dname in DECRYPTOR_INFO:
        dtok = dname.split(" ")
        if tail[:len(dtok)] == dtok and len(tail) > len(dtok):
            relic = " ".join(tail[len(dtok):])
            if relic in sde.name_to_id:
                return {"kind": "reverse", "runs": runs, "decryptor": dname,
                        "relic": relic}
    return None


def parse_build(sde, text):
    tokens = text.split()
    count = 1
    if len(tokens) > 1 and tokens[-1][:1] in ("x", "X") and is_int(tokens[-1][1:]):
        count = int(tokens[-1][1:])
        tokens = tokens[:-1]
    for i in range(len(tokens), 0, -1):
        name = " ".join(tokens[:i])
        resolved = sde.resolve(name)
        if resolved is None:
            continue
        spec = interpret_rest(sde, tokens[i:])
        if spec is None:
            continue
        spec["count"] = count
        spec["resolved"] = resolved
        return spec
    raise PlanError(f"could not parse build string '{text}'")


def read_nested_yaml(path):
    """Parse a small YAML mapping with at most one level of nesting."""
    result = {}
    parent = None
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            indented = line[:1] in (" ", "\t")
            key, _, value = line.partition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            if indented and parent is not None:
                target = result[parent]
            else:
                parent = None
                target = result
            if value == "":
                if not indented:
                    result[key] = {}
                    parent = key
                continue
            try:
                target[key] = float(value)
            except ValueError:
                target[key] = value
    return result


DEFAULT_SPLIT_DAYS = 3.0
MAX_SPLIT_DAYS = 30.0


def _cfg_number(cfg, key, default):
    value = cfg.get(key, default)
    if isinstance(value, dict) or isinstance(value, str):
        raise PlanError(f"invalid value for {key}")
    return value


def load_config(path):
    if not os.path.exists(path):
        raise PlanError(f"config file not found: {path}")
    cfg = read_nested_yaml(path)
    te_bonus = _cfg_number(cfg, "te_bonus", 0)
    skill = _cfg_number(cfg, "invention_skill", 5)
    if not 0 <= te_bonus <= 30:
        raise PlanError("te_bonus must be between 0 and 30")
    if skill != int(skill) or not 1 <= skill <= 5:
        raise PlanError("invention_skill must be between 1 and 5")
    split_days = _cfg_number(cfg, "split_days", DEFAULT_SPLIT_DAYS)
    if not 0 < split_days <= MAX_SPLIT_DAYS:
        raise PlanError("split_days must be greater than 0 and at most 30")
    defaults = cfg.get("component_bpo_defaults", {})
    if not isinstance(defaults, dict):
        raise PlanError("component_bpo_defaults must be a mapping")
    comp_me = _cfg_number(defaults, "me", 10)
    comp_te = _cfg_number(defaults, "te", 20)
    if comp_me != int(comp_me) or not 0 <= comp_me <= 10:
        raise PlanError("component_bpo_defaults.me must be between 0 and 10")
    if comp_te != int(comp_te) or not 0 <= comp_te <= 20:
        raise PlanError("component_bpo_defaults.te must be between 0 and 20")
    return {
        "te_bonus": te_bonus,
        "skill": int(skill),
        "split_days": min(MAX_SPLIT_DAYS, float(split_days)),
        "component_me": int(comp_me),
        "component_te": int(comp_te),
    }


def read_config(path):
    cfg = load_config(path)
    return cfg["te_bonus"], cfg["skill"]


def invention_inputs(sde, spec, product, bp, skill, pool=None):
    """Return (me, te, purchases dict) for an invention / RE build."""
    inv_bp = find_invented_bp(sde, product, bp)
    if inv_bp is None:
        raise PlanError(f"'{type_name(sde, product)}' cannot be invented")
    sources = sde.invention_sources[inv_bp]
    if spec["kind"] == "reverse":
        relic_id = sde.name_to_id[spec["relic"]]
        matches = [s for s in sources if s[0] == relic_id]
        if not matches:
            raise PlanError(f"'{spec['relic']}' cannot produce this blueprint")
        src, act, runs = matches[0]
        quality = RELIC_QUALITIES.get(relic_quality(spec["relic"]))
        if quality:
            base, base_runs = quality[1], quality[2]
        else:
            base = sde.probabilities.get((src, act, inv_bp), 0.0)
            base_runs = runs
    else:
        inv = sorted([s for s in sources if s[1] == INVENTION]) or sorted(sources)
        src, act, base_runs = inv[0]
        base = sde.probabilities.get((src, act, inv_bp), 0.0)
    mult, druns, dme, dte = DECRYPTOR_INFO[spec["decryptor"]]
    prob = min(1.0, chance(base, sde.skills.get((src, act), []), sde, skill, mult))
    if prob <= 0:
        raise PlanError("invention probability is zero")
    bp_runs = base_runs + druns
    runs = spec["runs"]
    if runs > bp_runs:
        raise PlanError(f"runs per job ({runs}) exceed invented blueprint runs "
                        f"({bp_runs})")
    jobs_per_bp = bp_runs // runs
    successes = -(-spec["count"] // jobs_per_bp)
    attempts = math.ceil(successes / prob - EPS)
    if pool is not None:
        # Invented copies of the same blueprint (same decryptor) share one
        # pool of attempts: only the extra attempts are charged.
        key = (inv_bp, spec["kind"], spec.get("relic"), spec["decryptor"])
        prior = pool.get(key, 0)
        before = math.ceil(prior / prob - EPS) if prior else 0
        attempts = math.ceil((prior + successes) / prob - EPS) - before
        pool[key] = prior + successes
    purchases = {}
    for mat, qty in sde.materials.get((src, act), []):
        purchases[mat] = purchases.get(mat, 0) + qty * attempts
    if spec["decryptor"] != "None":
        did = sde.name_to_id.get(spec["decryptor"])
        if did is not None:
            purchases[did] = purchases.get(did, 0) + attempts
    if spec["kind"] == "reverse":
        purchases[src] = purchases.get(src, 0) + attempts
    return BASE_ME + dme, BASE_TE + dte, purchases


def unit_volume(sde, tid):
    if sde.category_of(tid).get("categoryName") == "Ship":
        gname = sde.group_of(tid).get("groupName")
        if gname in sde.ship_volumes:
            return Decimal(str(sde.ship_volumes[gname]))
    try:
        return Decimal(sde.types[tid].get("volume", "0"))
    except InvalidOperation:
        return Decimal(0)


def format_volume(d):
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0")
        if text.endswith("."):
            text += "0"
    else:
        text += ".0"
    return text


def top_level_job(sde, spec, skill, pool=None):
    """Return (product, bp, activity, output qty, runs, count, me, te, purchases)."""
    product, bp, activity, qty = spec["resolved"]
    runs, count = spec["runs"], spec["count"]
    if runs < 1 or count < 1:
        raise PlanError("runs and number of jobs must be positive")
    purchases = {}
    me = te = 0
    if spec["kind"] == "normal":
        me, te = spec["me"], spec["te"]
        if not 0 <= me <= 10 or not 0 <= te <= 20:
            raise PlanError("ME must be 0-10 and TE 0-20")
    elif spec["kind"] in ("invention", "reverse"):
        inv_bp = find_invented_bp(sde, product, bp)
        if inv_bp is not None:
            bp = inv_bp
            activity, qty = next((a, q) for a, p, q in sde.bp_products[bp]
                                 if p == product)
        me, te, purchases = invention_inputs(sde, spec, product, bp, skill, pool)
    return product, bp, activity, qty, runs, count, me, te, purchases


def job_days_per_run(sde, bp, activity, te, te_bonus):
    seconds = sde.activity_time.get((bp, activity), 0)
    return seconds * (1 - te / 100) * (1 - te_bonus / 100) / 86400


def job_days(sde, bp, activity, runs, te, te_bonus):
    seconds = sde.activity_time.get((bp, activity), 0)
    days = seconds * runs * (1 - te / 100) * (1 - te_bonus / 100) / 86400
    return round(days + EPS, 2)


def split_runs(n, days_per_run, split_days):
    """Split a job of n runs; return list of (runs, job count)."""
    # A single job reaching the threshold is split (spec example: 30 runs of
    # exactly 0.1 day with split_days 3 -> 2 x 15), but split jobs may last up
    # to exactly the threshold: max_runs = floor(split_days / days_per_run).
    if n <= 1 or days_per_run <= 0 or n * days_per_run < split_days - EPS:
        return [(n, 1)]
    max_runs = max(1, math.floor(split_days / days_per_run + EPS))
    t = max(2, -(-n // max_runs))
    b, x = divmod(n, t)
    if b + 1 == max_runs and x > t / 2 and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = divmod(n, t)
    parts = []
    if x:
        parts.append((b + 1, x))
    if t - x:
        parts.append((b, t - x))
    return parts


def material_row(sde, tid, to_buy, end_amount=0):
    return (type_name(sde, tid), to_buy,
            format_volume(unit_volume(sde, tid) * to_buy), 0, end_amount)


CAPITAL_SHIP_GROUPS = {
    "Capital Industrial Ship", "Carrier", "Dreadnought", "Lancer Dreadnought",
    "Force Auxiliary", "Freighter", "Jump Freighter", "Supercarrier", "Titan",
}


def is_t1_capital_ship(sde, tid):
    if sde.category_of(tid).get("categoryName") != "Ship":
        return False
    if sde.tech_level(tid) != "Tech I":
        return False
    gname = sde.group_of(tid).get("groupName")
    return gname in CAPITAL_SHIP_GROUPS or sde.ship_volumes.get(gname, 0) >= 1e6


def component_recipe(sde, tid):
    """Return (bp, activity, output qty) used to build a component, or None."""
    options = sde.product_bps.get(tid)
    if not options:
        return None
    act, bp, qty = sorted(options)[0]
    return bp, act, max(1, qty)


def add_jobs(sde, jobs, needs, bp, activity, me, te, te_bonus, split_days,
             runs, count):
    """Split a job of `runs` runs (repeated `count` times), record the jobs and
    accumulate the materials consumed into `needs`."""
    per_run = job_days_per_run(sde, bp, activity, te, te_bonus)
    job_me = me if activity == MANUFACTURING else 0
    for part_runs, part_count in split_runs(runs, per_run, split_days):
        total = part_count * count
        jobs.append((type_name(sde, bp), part_runs,
                     job_days(sde, bp, activity, part_runs, te, te_bonus), total))
        out = max(1, next((q for a, _p, q in sde.bp_products.get(bp, [])
                           if a == activity), 1))
        for mat, qty in sde.materials.get((bp, activity), []):
            if activity == MANUFACTURING:
                amount = material_amount(qty, job_me, part_runs)
            else:
                # Reaction inputs: per-unit ratio applied to the units produced.
                amount = max(part_runs, math.ceil(part_runs * out * (qty / out)))
            needs[mat] = needs.get(mat, 0) + amount * total


class Ledger:
    """Tracks stock, consumption, production and purchases per item."""

    def __init__(self, stocks, targets):
        self.stocks = dict(stocks)
        self.targets = dict(targets)
        self.consumed = {}
        self.produced = {}
        self.bought = {}
        self.inv_pool = {}

    def consume(self, tid, qty):
        if qty:
            self.consumed[tid] = self.consumed.get(tid, 0) + qty

    def produce(self, tid, qty):
        if qty:
            self.produced[tid] = self.produced.get(tid, 0) + qty

    def buy(self, tid, qty):
        if qty > 0:
            self.bought[tid] = self.bought.get(tid, 0) + qty

    def shortfall(self, tid, consumed=None):
        """Quantity missing to cover consumption plus the stock target."""
        if consumed is None:
            consumed = self.consumed.get(tid, 0)
        return max(0, consumed + self.targets.get(tid, 0)
                   - self.stocks.get(tid, 0) - self.produced.get(tid, 0)
                   - self.bought.get(tid, 0))

    def rows(self, sde):
        involved = set(self.consumed) | set(self.produced) | set(self.bought)
        rows = []
        for tid in involved:
            start = self.stocks.get(tid, 0)
            buy = self.bought.get(tid, 0)
            end = (start + self.produced.get(tid, 0) + buy
                   - self.consumed.get(tid, 0))
            if start == 0 and buy == 0 and end == 0:
                continue
            rows.append((type_name(sde, tid), buy,
                         format_volume(unit_volume(sde, tid) * buy), start, end))
        rows.sort(key=lambda r: r[0])
        return rows


def component_me_te(sde, tid, activity, cfg):
    if is_t1_capital_ship(sde, tid) or activity != MANUFACTURING:
        return 0, 0
    return cfg["component_me"], cfg["component_te"]


def build_item(sde, ledger, jobs, needs, tid, amount, cfg):
    """Build at least `amount` units of `tid`; inventable items are built from
    invented blueprints (no decryptor). Materials are accumulated in `needs`."""
    recipe = component_recipe(sde, tid)
    cbp, cact, cqty = recipe
    runs = -(-amount // cqty)
    inv_bp = find_invented_bp(sde, tid, cbp)
    if inv_bp is not None:
        cact, cqty = next((a, max(1, q)) for a, p, q in sde.bp_products[inv_bp]
                          if p == tid)
        runs = -(-amount // cqty)
        spec = {"kind": "invention", "runs": 1, "count": runs,
                "decryptor": "None"}
        me, te, purchases = invention_inputs(sde, spec, tid, inv_bp, cfg["skill"],
                                             ledger.inv_pool)
        for mat, qty in purchases.items():
            ledger.consume(mat, qty)
        bp_runs = runs
        sources = sde.invention_sources[inv_bp]
        inv = sorted([x for x in sources if x[1] == INVENTION]) or sorted(sources)
        bp_runs = max(1, inv[0][2])
        full, rest = divmod(runs, bp_runs)
        if full:
            add_jobs(sde, jobs, needs, inv_bp, cact, me, te, cfg["te_bonus"],
                     cfg["split_days"], bp_runs, full)
        if rest:
            add_jobs(sde, jobs, needs, inv_bp, cact, me, te, cfg["te_bonus"],
                     cfg["split_days"], rest, 1)
    else:
        me, te = component_me_te(sde, tid, cact, cfg)
        add_jobs(sde, jobs, needs, cbp, cact, me, te, cfg["te_bonus"],
                 cfg["split_days"], runs, 1)
    ledger.produce(tid, runs * cqty)


def build_plan(sde, spec, cfg, stocks=None, targets=None):
    """Plan without --build-all: only the top job (and stock targets) are built."""
    ledger = Ledger(stocks or {}, targets or {})
    product, bp, activity, _qty, runs, count, me, te, purchases = \
        top_level_job(sde, spec, cfg["skill"], ledger.inv_pool)
    job_me = me if activity == MANUFACTURING else 0
    for mat, qty in purchases.items():
        ledger.consume(mat, qty)
    for mat, qty in sde.materials.get((bp, activity), []):
        ledger.consume(mat, material_amount(qty, job_me, runs) * count)
    jobs = [(type_name(sde, bp), runs,
             job_days(sde, bp, activity, runs, te, cfg["te_bonus"]), count)]
    # The main job's output is delivered: it does not count toward a stock
    # target of the same item (targets are extra stock on top of the build).
    # Consumption of the main build is bought; stock targets of buildable
    # items are built (their own inputs are bought).
    for tid in sorted(ledger.targets):
        if component_recipe(sde, tid) is None:
            continue
        consumed = ledger.consumed.get(tid, 0)
        ledger.buy(tid, max(0, consumed - ledger.stocks.get(tid, 0)))
        missing = ledger.shortfall(tid)
        if missing > 0:
            needs = {}
            build_item(sde, ledger, jobs, needs, tid, missing, cfg)
            for mat, qty in needs.items():
                ledger.consume(mat, qty)
    for tid in sorted(ledger.consumed):
        ledger.buy(tid, ledger.shortfall(tid))
    for tid in sorted(ledger.targets):
        ledger.buy(tid, ledger.shortfall(tid))
    return ledger.rows(sde), jobs


def build_all_plan(sde, spec, cfg, stocks=None, targets=None):
    ledger = Ledger(stocks or {}, targets or {})
    product, bp, activity, _qty, runs, count, me, te, purchases = \
        top_level_job(sde, spec, cfg["skill"], ledger.inv_pool)
    needs = {}
    jobs = []
    add_jobs(sde, jobs, needs, bp, activity, me, te, cfg["te_bonus"],
             cfg["split_days"], runs, count)
    raw = set(purchases)
    # The main job's output is delivered and does not count toward a stock
    # target of the same item.
    for mat, qty in purchases.items():
        ledger.consume(mat, qty)

    # Topological order of buildable components (consumers before inputs).
    order = []
    state = {}

    def visit(tid):
        if state.get(tid) == 2:
            return
        if state.get(tid) == 1:
            raise PlanError("cyclic build tree")
        state[tid] = 1
        recipe = component_recipe(sde, tid)
        if recipe is not None:
            for mat, _q in sde.materials.get((recipe[0], recipe[1]), []):
                visit(mat)
        state[tid] = 2
        order.append(tid)

    for mat in sorted(set(needs) | set(ledger.targets)):
        visit(mat)
    order.reverse()

    for tid in order:
        ledger.consume(tid, needs.pop(tid, 0))
        missing = ledger.shortfall(tid)
        if missing <= 0:
            continue
        recipe = component_recipe(sde, tid)
        if recipe is None or tid in raw or (tid == product
                                            and tid not in ledger.targets):
            ledger.buy(tid, missing)
            continue
        build_item(sde, ledger, jobs, needs, tid, missing, cfg)
    for tid, qty in needs.items():
        ledger.consume(tid, qty)
    for tid in sorted(set(ledger.consumed) | set(ledger.targets)):
        ledger.buy(tid, ledger.shortfall(tid))
    return ledger.rows(sde), jobs


def read_stock_file(sde, path):
    """Parse '{Item Name} {Quantity} ...' lines; anything after is ignored."""
    if not os.path.exists(path):
        raise PlanError(f"file not found: {path}")
    result = {}
    with open(path, encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            tokens = raw.split()
            if not tokens:
                continue
            found = None
            fallback = None
            for i in range(1, len(tokens)):
                qty = tokens[i].replace(",", "")
                if not qty.isdigit():
                    continue
                name = " ".join(tokens[:i])
                if fallback is None:
                    fallback = (name, int(qty))
                if name in sde.name_to_id:
                    found = (name, int(qty))
                    break
            if found is None:
                if fallback is None:
                    raise PlanError(f"{path}:{lineno}: expected "
                                    "'{Item Name} {Quantity}'")
                raise PlanError(f"{path}:{lineno}: unknown item '{fallback[0]}'")
            tid = sde.name_to_id[found[0]]
            result[tid] = result.get(tid, 0) + found[1]
    return result


def cmd_plan(args):
    if not os.path.isdir(args.sde):
        print(f"Error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    try:
        cfg = load_config(args.config)
        sde = SDE(args.sde)
        spec = parse_build(sde, args.build)
        stocks = read_stock_file(sde, args.stocks) if args.stocks else {}
        targets = read_stock_file(sde, args.targets) if args.targets else {}
        planner = build_all_plan if args.build_all else build_plan
        materials, jobs = planner(sde, spec, cfg, stocks, targets)
    except PlanError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    os.makedirs(args.output, exist_ok=True)
    with open(os.path.join(args.output, "materials.csv"), "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        for name, qty, vol, start, end in materials:
            w.writerow([name, qty, vol, start, end])
    jobs.sort(key=lambda j: (j[0], j[1], j[3], j[2]))
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for name, runs, days, count in jobs:
            w.writerow([name, runs, str(days), count])
    return 0


def skill_level(value):
    try:
        level = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid skill level: {value}")
    if not 1 <= level <= 5:
        raise argparse.ArgumentTypeError("skill level must be between 1 and 5")
    return level


def material_efficiency(value):
    try:
        me = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid material efficiency: {value}")
    if not 0 <= me <= 10:
        raise argparse.ArgumentTypeError(
            "material efficiency must be an integer between 0 and 10")
    return me


def time_efficiency(value):
    try:
        te = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid time efficiency: {value}")
    if not 0 <= te <= 20 or te % 2:
        raise argparse.ArgumentTypeError(
            "time efficiency must be an even integer between 0 and 20")
    return te


def main(argv=None):
    parser = argparse.ArgumentParser(description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact typeName of a product or blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--material-efficiency", "-me", type=material_efficiency,
                   default=0, help="Material efficiency (0-10)")
    p.add_argument("--time-efficiency", "-te", type=time_efficiency,
                   default=0, help="Time efficiency (even, 0-20)")
    p.add_argument("--display-waste", "-waste", action="store_true",
                   help="Show material waste compared to ME 10")
    p.set_defaults(func=cmd_recipe)
    p = sub.add_parser("invention",
                       help="Plan invention / reverse engineering for a product")
    p.add_argument("name", help="Exact typeName of a product or blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--skill", type=skill_level, default=5,
                   help="Level (1-5) used for all relevant skills")
    p.set_defaults(func=cmd_invention)
    p = sub.add_parser("plan", help="Create a build plan for an item")
    p.add_argument("build", help="Build string, e.g. 'Barrage L 10 None x10'")
    p.add_argument("--config", required=True, help="YAML build config file")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--output", required=True, help="Output directory")
    p.add_argument("--build-all", action="store_true",
                   help="Also build every buildable component in the tree")
    p.add_argument("--stocks", help="Text file of items currently on hand")
    p.add_argument("--targets", help="Text file of stock levels to maintain")
    p.set_defaults(func=cmd_plan)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
