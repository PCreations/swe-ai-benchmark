#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import math
import re
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

MANUFACTURING = 1
REACTIONS = 11
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (REVERSE_ENGINEERING, INVENTION)
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {"Tech I", "Tech II", "Tech III"}


def _none(value):
    return None if value in (None, "", "None") else value


def read_csv(sde_dir, name):
    path = Path(sde_dir) / f"{name}.csv.bz2"
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def read_simple_yaml(path):
    """Parse a flat `key: value` YAML mapping (as used by ship_volumes.yaml)."""
    result = {}
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip() or line.startswith((" ", "\t")) or ":" not in line:
                continue
            key, _, value = line.rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            if not value:
                continue
            try:
                result[key] = float(value)
            except ValueError:
                result[key] = value
    return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = Path(sde_dir)
        self.types = {}
        self.names = {}
        for row in read_csv(sde_dir, "invTypes"):
            if row.get("published") != "1":
                continue
            tid = int(row["typeID"])
            self.types[tid] = row
            self.names.setdefault(row["typeName"], tid)
        self.groups = {int(r["groupID"]): r for r in read_csv(sde_dir, "invGroups")}
        self.categories = {int(r["categoryID"]): r for r in read_csv(sde_dir, "invCategories")}
        self.market_groups = {int(r["marketGroupID"]): r for r in read_csv(sde_dir, "invMarketGroups")}
        self.meta_groups = {int(r["metaGroupID"]): r["metaGroupName"] for r in read_csv(sde_dir, "invMetaGroups")}
        self.meta_types = {}
        for r in read_csv(sde_dir, "invMetaTypes"):
            mg = _none(r.get("metaGroupID"))
            if mg is not None:
                self.meta_types[int(r["typeID"])] = int(mg)

        self.times = {}
        for r in read_csv(sde_dir, "industryActivity"):
            self.times[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        # blueprint typeID -> (activityID, productTypeID, quantity)
        self.bp_products = {}
        # product typeID -> list of (blueprintID, activityID, quantity)
        self.product_bps = {}
        # invented blueprint typeID -> list of (sourceTypeID, activityID, runs)
        self.invention_sources = {}
        for r in read_csv(sde_dir, "industryActivityProducts"):
            act = int(r["activityID"])
            if act in INVENTION_ACTIVITIES:
                src, target = int(r["typeID"]), int(r["productTypeID"])
                if src in self.types and target in self.types:
                    self.invention_sources.setdefault(target, []).append((src, act, int(r["quantity"])))
                continue
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            if bp not in self.types or prod not in self.types:
                continue
            self.bp_products.setdefault(bp, (act, prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act, qty))

        self.materials = {}
        for r in read_csv(sde_dir, "industryActivityMaterials"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES and act not in INVENTION_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append((int(r["materialTypeID"]), int(r["quantity"])))

        ship_file = self.dir / "ship_volumes.yaml"
        self.ship_volumes = read_simple_yaml(ship_file) if ship_file.exists() else {}

    # -- lookups -----------------------------------------------------------
    def resolve_recipe(self, name):
        """Return (blueprintID, activityID, productID, quantity) for a name."""
        tid = self.names.get(name)
        if tid is None:
            raise KeyError(f"Unknown item: {name}")
        if tid in self.bp_products:
            act, prod, qty = self.bp_products[tid]
            return tid, act, prod, qty
        options = self.product_bps.get(tid)
        if not options:
            raise KeyError(f"No recipe found for: {name}")
        bp, act, qty = sorted(options, key=lambda o: (o[1], o[0]))[0]
        return bp, act, tid, qty

    def is_buildable(self, type_id):
        return type_id in self.product_bps

    def group_path(self, type_id):
        group = self.groups[int(self.types[type_id]["groupID"])]
        category = self.categories[int(group["categoryID"])]
        return category["categoryName"], group["groupName"]

    def market_path(self, type_id):
        mg = _none(self.types[type_id].get("marketGroupID"))
        parts = []
        seen = set()
        while mg is not None and int(mg) in self.market_groups and int(mg) not in seen:
            seen.add(int(mg))
            row = self.market_groups[int(mg)]
            parts.append(row["marketGroupName"])
            mg = _none(row.get("parentGroupID"))
        return " > ".join(reversed(parts)) if parts else "None"

    def tech_level(self, type_id):
        name = self.meta_groups.get(self.meta_types.get(type_id))
        return name if name in TECH_LEVELS else "Tech I"

    def volume(self, type_id):
        category, group = self.group_path(type_id)
        if category == "Ship" and group in self.ship_volumes:
            return f"{float(self.ship_volumes[group]):.2f}"
        raw = _none(self.types[type_id].get("volume"))
        return str(float(raw)) if raw is not None else "0.0"


def format_table(rows, header=("Item", "Quantity", "Buildable")):
    n = len(header)
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i]) for i in range(n)]
    out = ["| " + " | ".join(h.ljust(w) for h, w in zip(header, widths)) + " |"]
    seps = [":" + "-" * w + ":" for w in widths[:-1]] + ["-" * (widths[-1] + 1) + ":"]
    out.append("|" + "|".join(seps) + "|")
    for r in rows:
        out.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    return out


MAX_ME = 10


def required_amount(per_run, me, runs=1):
    """ceil(max(1, per_run * (1 - ME/100) * runs)) using exact integer arithmetic."""
    scaled = per_run * (100 - me) * runs  # value * 100
    return max(1, -(-scaled // 100))


def cmd_recipe(args):
    sde = SDE(args.sde)
    try:
        bp, act, prod, qty = sde.resolve_recipe(" ".join(args.name))
    except KeyError as exc:
        print(f"Error: {exc.args[0]}", file=sys.stderr)
        return 1
    category, group = sde.group_path(prod)
    seconds = sde.times.get((bp, act), 0)
    me = args.material_efficiency if act == MANUFACTURING else 0
    rows = []
    for mat_id, mat_qty in sde.materials.get((bp, act), []):
        mat = sde.types.get(mat_id)
        mat_name = mat["typeName"] if mat else str(mat_id)
        amount = required_amount(mat_qty, me)
        row = [mat_name, str(amount)]
        if args.display_waste:
            best = required_amount(mat_qty, MAX_ME) if act == MANUFACTURING else amount
            row.append(str(amount - best))
        row.append("Yes" if sde.is_buildable(mat_id) else "No")
        rows.append(tuple(row))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        f"ITEM: {sde.types[prod]['typeName']} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {sde.volume(prod)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {-(-seconds * (100 - args.time_efficiency) // 6000)}",
    ]
    header = ("Item", "Quantity", "Waste", "Buildable") if args.display_waste else ("Item", "Quantity", "Buildable")
    lines.extend(format_table(rows, header))
    print("\n".join(lines))
    return 0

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
# relic quality -> (base chance, base runs), in display order
RELIC_QUALITIES = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]
BASE_ME, BASE_TE = 2, 4


def relic_quality(name):
    words = name.split()
    for idx, (quality, _, _) in enumerate(RELIC_QUALITIES):
        if quality in words:
            return idx
    return None


def format_percent(probability):
    return f"{probability * 100:.2f}"


def success_chance(base, skill, science_count, encryption_count, multiplier):
    skill_factor = 1
    for _ in range(science_count):
        skill_factor += skill / 30
    for _ in range(encryption_count):
        skill_factor += skill / 40
    chance = base * skill_factor * (1 + multiplier / 100)
    return min(1.0, max(0.0, chance))


def resolve_invention(sde, name):
    """Return (productID, inventedBlueprintID, [(sourceID, activityID, runs)])."""
    tid = sde.names.get(name)
    if tid is None:
        raise KeyError(f"Unknown item: {name}")
    if tid in sde.bp_products:
        bp, prod = tid, sde.bp_products[tid][1]
        candidates = [bp]
    else:
        prod = tid
        candidates = [bp for bp, act, _ in sorted(sde.product_bps.get(tid, []), key=lambda o: (o[1], o[0]))]
    for bp in candidates:
        sources = sde.invention_sources.get(bp)
        if sources:
            return prod, bp, sorted(sources, key=lambda o: (o[1] != INVENTION, o[0]))
    raise KeyError(f"No invention or reverse engineering found for: {name}")


def invention_skill_names(sde, skills_by_key, src, act):
    names = {sde.types[t]["typeName"] if t in sde.types else str(t) for t in skills_by_key.get((src, act), [])}
    return sorted(names, key=lambda n: (n.lower(), n))


def skill_counts(skill_names):
    """Return (science skill count, encryption skill count)."""
    encryption = sum(1 for n in skill_names if "Encryption Methods" in n)
    return len(skill_names) - encryption, encryption


def format_row(values, widths):
    return "|" + "|".join(" " + v.ljust(w) for v, w in zip(values, widths)) + "|"


def cmd_invention(args):
    sde = SDE(args.sde)
    name = " ".join(args.name)
    try:
        prod, target_bp, sources = resolve_invention(sde, name)
    except KeyError as exc:
        print(f"Error: {exc.args[0]}", file=sys.stderr)
        return 1

    probabilities = {}
    for r in read_csv(args.sde, "industryActivityProbabilities"):
        key = (int(r["typeID"]), int(r["activityID"]), int(r["productTypeID"]))
        probabilities[key] = float(r["probability"])
    skills_by_key = {}
    for r in read_csv(args.sde, "industryActivitySkills"):
        key = (int(r["typeID"]), int(r["activityID"]))
        skills_by_key.setdefault(key, []).append(int(r["skillID"]))

    tech = sde.tech_level(prod)
    is_t3 = tech == "Tech III"
    if not is_t3 and tech != "Tech II":
        tech = "Tech II"

    src, act, _ = sources[0]
    type_name = lambda t: sde.types[t]["typeName"] if t in sde.types else str(t)
    materials = sde.materials.get((src, act), [])
    datacores = sorted({type_name(m) for m, _ in materials}, key=lambda n: (n.lower(), n))
    per_run = max((q for _, q in materials), default=0)
    skill_names = invention_skill_names(sde, skills_by_key, src, act)
    science, encryption = skill_counts(skill_names)
    seconds = sde.times.get((src, act), 0)

    def chance(base, mult):
        return format_percent(success_chance(base, args.skill, science, encryption, mult))

    category, group = sde.group_path(prod)
    lines = [
        f"ITEM: {type_name(prod)} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {type_name(src)} ({src})")
    lines += [
        f"Datacores: {', '.join(datacores)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {math.ceil(seconds / 60)}",
        "Probabilities:",
    ]
    decryptors = sorted(DECRYPTORS, key=lambda d: (d[0] != "None", d[0].lower()))
    if is_t3:
        widths = [29, 32, 12, 5, 3, 3]
        lines.append(format_row(["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"], widths))
        lines.append("|" + "|".join("-" * (w + 1) for w in widths) + "|")
        relics = []
        for rsrc, ract, _ in sources:
            q = relic_quality(type_name(rsrc))
            if q is not None:
                relics.append((q, type_name(rsrc).lower(), rsrc))
        for q, _, rsrc in sorted(relics):
            _, base, base_runs = RELIC_QUALITIES[q]
            for dname, mult, runs, me, te in decryptors:
                lines.append(format_row([type_name(rsrc), dname, chance(base, mult), str(base_runs + runs),
                                         str(BASE_ME + me), str(BASE_TE + te)], widths))
    else:
        base = probabilities.get((src, act, target_bp), 0.0)
        base_runs = sources[0][2]
        widths = [32, 12, 5, 3, 3]
        lines.append(format_row(["Decryptor", "Probability", "Runs", "ME", "TE"], widths))
        lines.append("|" + "|".join("-" * (w + 1) for w in widths) + "|")
        for dname, mult, runs, me, te in decryptors:
            lines.append(format_row([dname, chance(base, mult), str(base_runs + runs),
                                     str(BASE_ME + me), str(BASE_TE + te)], widths))
    print("\n".join(lines))
    return 0


# --------------------------------------------------------------------------
# plan command
# --------------------------------------------------------------------------
DECRYPTOR_BY_NAME = {d[0].lower(): d for d in DECRYPTORS}
SECONDS_PER_DAY = 86400


def _is_int(token):
    return re.fullmatch(r"\d+", token) is not None


class BuildSpec:
    def __init__(self, name, runs, count, me=0, te=0, decryptor=None, relic=None, invented=False):
        self.name = name
        self.runs = runs
        self.count = count
        self.me = me
        self.te = te
        self.decryptor = decryptor  # decryptor tuple (or the "None" tuple) for invention
        self.relic = relic  # relic type name for reverse engineering
        self.invented = invented


def _parse_rest(name, rest, count, sde):
    """Interpret the tokens after the item name. Returns a BuildSpec or None."""
    if not rest:
        return BuildSpec(name, 1, count)
    if not _is_int(rest[0]):
        return None
    runs = int(rest[0])
    tail = rest[1:]
    if not tail:
        return BuildSpec(name, runs, count)
    if len(tail) == 2 and all(_is_int(t) for t in tail):
        return BuildSpec(name, runs, count, me=int(tail[0]), te=int(tail[1]))
    # Invention / reverse engineering: decryptor name (possibly multi-word), optional relic name.
    for split in range(len(tail), 0, -1):
        dec = DECRYPTOR_BY_NAME.get(" ".join(tail[:split]).lower())
        if dec is None:
            continue
        relic_tokens = tail[split:]
        if not relic_tokens:
            return BuildSpec(name, runs, count, decryptor=dec, invented=True)
        relic = " ".join(relic_tokens)
        if relic in sde.names:
            return BuildSpec(name, runs, count, decryptor=dec, relic=relic, invented=True)
    return None


def parse_build_string(text, sde):
    tokens = text.split()
    count = 1
    if tokens and re.fullmatch(r"[xX]\d+", tokens[-1]):
        count = int(tokens[-1][1:])
        tokens = tokens[:-1]
    for i in range(len(tokens), 0, -1):
        name = " ".join(tokens[:i])
        if name not in sde.names:
            continue
        spec = _parse_rest(name, tokens[i:], count, sde)
        if spec is not None:
            return spec
    raise ValueError(f"Could not parse build string: {text}")


def load_probabilities(sde_dir):
    probabilities = {}
    for r in read_csv(sde_dir, "industryActivityProbabilities"):
        probabilities[(int(r["typeID"]), int(r["activityID"]), int(r["productTypeID"]))] = float(r["probability"])
    return probabilities


def load_skills(sde_dir):
    skills_by_key = {}
    for r in read_csv(sde_dir, "industryActivitySkills"):
        skills_by_key.setdefault((int(r["typeID"]), int(r["activityID"])), []).append(int(r["skillID"]))
    return skills_by_key


def _ceil(value):
    """Ceiling that tolerates floating point noise just above an integer."""
    return math.ceil(round(value, 9))


def job_material_amount(per_run, runs, me):
    """max(runs, ceil(per_run * runs * (1 - ME/100))) with exact integer arithmetic."""
    scaled = per_run * (100 - me) * runs
    return max(runs, -(-scaled // 100))


def type_volume(sde, type_id):
    if type_id in sde.types:
        category, group = sde.group_path(type_id)
        if category == "Ship" and group in sde.ship_volumes:
            return Decimal(str(sde.ship_volumes[group]))
    raw =_none(sde.types[type_id].get("volume")) if type_id in sde.types else None
    return Decimal(raw) if raw is not None else Decimal(0)


def format_volume(value):
    return str(float(value))


def plan_invention(sde, spec, bp, config, purchases):
    """Add invention / reverse engineering inputs to purchases; return (ME, TE)."""
    _, _, sources = resolve_invention(sde, spec.name)
    dname, mult, dec_runs, dec_me, dec_te = spec.decryptor
    if spec.relic is not None:
        relic_id = sde.names[spec.relic]
        matching = [s for s in sources if s[0] == relic_id]
        if not matching:
            raise ValueError(f"{spec.relic} cannot be used to reverse engineer {spec.name}")
        src, act, _ = matching[0]
        q = relic_quality(spec.relic)
        if q is None:
            raise ValueError(f"Unknown relic quality: {spec.relic}")
        _, base_chance, base_runs = RELIC_QUALITIES[q]
    else:
        src, act, base_runs = sources[0]
        base_chance = load_probabilities(sde.dir).get((src, act, bp), 0.0)
    skill_names = invention_skill_names(sde, load_skills(sde.dir), src, act)
    science, encryption = skill_counts(skill_names)
    chance = success_chance(base_chance, config["invention_skill"], science, encryption, mult)
    if chance <= 0:
        raise ValueError(f"Invention for {spec.name} cannot succeed")
    max_runs = base_runs + dec_runs
    blueprints = _ceil(spec.runs * spec.count / max_runs)
    attempts = _ceil(blueprints / chance)
    for mat_id, qty in sde.materials.get((src, act), []):
        purchases[mat_id] = purchases.get(mat_id, 0) + qty * attempts
    if dname != "None":
        dec_id = sde.names[dname]
        purchases[dec_id] = purchases.get(dec_id, 0) + attempts
    if spec.relic is not None:
        purchases[relic_id] = purchases.get(relic_id, 0) + attempts
    return BASE_ME + dec_me, BASE_TE + dec_te


def read_config_yaml(path):
    """Parse a simple YAML mapping with at most one level of nested mappings."""
    result = {}
    current = None
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            indented = line.startswith((" ", "\t"))
            key, _, value = line.strip().partition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            if indented and current is not None:
                if value:
                    current[key] = value
                continue
            if not value:
                current = {}
                result[key] = current
            else:
                current = None
                result[key] = value
    return result


def _config_number(raw, key, default, kind=int):
    value = raw.get(key, default)
    if isinstance(value, dict):
        raise ValueError(f"{key} must be a number")
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number")
    if kind is int:
        if num != int(num):
            raise ValueError(f"{key} must be an integer")
        return int(num)
    return num


def load_config(path):
    raw = read_config_yaml(path)
    te_bonus = _config_number(raw, "te_bonus", 0)
    skill = _config_number(raw, "invention_skill", 5)
    split_days = _config_number(raw, "split_days", 3.0, float)
    defaults = raw.get("component_bpo_defaults") or {}
    if not isinstance(defaults, dict):
        raise ValueError("component_bpo_defaults must be a mapping")
    comp_me = _config_number(defaults, "me", 10)
    comp_te = _config_number(defaults, "te", 20)
    if not 0 <= te_bonus <= 30:
        raise ValueError("te_bonus must be an integer between 0 and 30")
    if not 1 <= skill <= 5:
        raise ValueError("invention_skill must be an integer between 1 and 5")
    if not 0 < split_days <= 30:
        raise ValueError("split_days must be a number greater than 0 and at most 30")
    if not 0 <= comp_me <= 10:
        raise ValueError("component_bpo_defaults.me must be an integer between 0 and 10")
    if not 0 <= comp_te <= 20:
        raise ValueError("component_bpo_defaults.te must be an integer between 0 and 20")
    return {"te_bonus": te_bonus, "invention_skill": skill, "split_days": min(30.0, split_days),
            "component_me": comp_me, "component_te": comp_te}


CAPITAL_GROUPS = {"Capital Industrial Ship", "Carrier", "Dreadnought", "Lancer Dreadnought", "Force Auxiliary",
                  "Freighter", "Jump Freighter", "Supercarrier", "Titan"}


def is_t1_capital(sde, type_id):
    if type_id not in sde.types:
        return False
    category, group = sde.group_path(type_id)
    if category != "Ship" or sde.tech_level(type_id) != "Tech I":
        return False
    return group in CAPITAL_GROUPS or float(sde.ship_volumes.get(group, 0) or 0) >= 1000000


def split_runs(runs, seconds_per_run, te, te_bonus, split_days):
    """Split a job of `runs` runs. Returns a list of (runs, job_count)."""
    if runs <= 1:
        return [(runs, 1)]
    limit = Fraction(str(min(30.0, float(split_days))))
    # Real time of one run (time less TE and skill TE bonus) in days, computed exactly
    # so that e.g. 100 runs of 0.1 day are exactly 10 days (no floating point noise).
    exact_per_run = Fraction(seconds_per_run * (100 - te) * (100 - te_bonus), 10000 * SECONDS_PER_DAY)
    if exact_per_run <= 0:
        return [(runs, 1)]
    total_days = runs * exact_per_run
    # Largest number of runs whose exact duration does not exceed the limit.
    max_runs = max(1, math.floor(limit / exact_per_run))
    # A job reaching the threshold is split (the spec example splits a single
    # 30-run, exactly 3.0 day job at split_days 3 into 2 x 15 runs).
    if total_days < limit:
        return [(runs, 1)]
    n = runs
    t = min(n, max(2, -(-n // max_runs)))
    b, x = n // t, n % t
    if b + 1 == max_runs and x > t / 2 and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = n // t, n % t
    parts = []
    if x:
        parts.append((b + 1, x))
    if t - x:
        parts.append((b, t - x))
    return parts


def job_days(sde_seconds, runs, te, te_bonus):
    seconds = sde_seconds * runs
    return round(seconds * (100 - te) * (100 - te_bonus) / 10000 / SECONDS_PER_DAY, 2)


def build_order(sde, roots):
    """Products reachable from roots, ordered so consumers precede their inputs."""
    if not isinstance(roots, (list, tuple)):
        roots = [roots]
    order, state = [], {}

    def visit(tid):
        stack = [(tid, iter(recipe_inputs(sde, tid)))]
        state[tid] = 1
        while stack:
            node, it = stack[-1]
            nxt = None
            for child in it:
                if sde.is_buildable(child) and child not in state:
                    nxt = child
                    break
            if nxt is None:
                stack.pop()
                state[node] = 2
                order.append(node)
            else:
                state[nxt] = 1
                stack.append((nxt, iter(recipe_inputs(sde, nxt))))

    for root in roots:
        if root not in state:
            visit(root)
    order.reverse()
    return order


def product_recipe(sde, tid):
    options = sde.product_bps.get(tid)
    if not options:
        return None
    bp, act, qty = sorted(options, key=lambda o: (o[1], o[0]))[0]
    return bp, act, qty


def recipe_inputs(sde, tid):
    recipe = product_recipe(sde, tid)
    if recipe is None:
        return []
    return [m for m, _ in sde.materials.get((recipe[0], recipe[1]), [])]


def read_quantity_file(path, sde):
    """Parse lines of '{Item Name} {Quantity} ...anything'. Returns {typeID: quantity}."""
    result = {}
    if path is None:
        return result
    with open(path, encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            tokens = raw.split()
            if not tokens or tokens[0].startswith("#"):
                continue
            for i in range(len(tokens) - 1, 0, -1):
                name = " ".join(tokens[:i])
                if name in sde.names and re.fullmatch(r"[+]?\d+", tokens[i].replace(",", "")):
                    tid = sde.names[name]
                    result[tid] = result.get(tid, 0) + int(tokens[i].replace(",", ""))
                    break
            else:
                raise ValueError(f"{path}:{lineno}: could not parse line: {raw.strip()}")
    return result


def inventable(sde, tid):
    try:
        resolve_invention(sde, sde.types[tid]["typeName"])
    except (KeyError, ValueError):
        return False
    return True


def cmd_plan(args):
    try:
        config = load_config(args.config)
        sde = SDE(args.sde)
        spec = parse_build_string(" ".join(args.build), sde)
        bp, act, prod, _ = sde.resolve_recipe(spec.name)
        stock = read_quantity_file(getattr(args, "stocks", None), sde)
        targets = read_quantity_file(getattr(args, "targets", None), sde)
        purchases = {}
        if spec.invented:
            me, te = plan_invention(sde, spec, bp, config, purchases)
        else:
            me, te = spec.me, spec.te
    except (KeyError, ValueError, OSError) as exc:
        print(f"Error: {exc.args[0] if exc.args else exc}", file=sys.stderr)
        return 1
    if act != MANUFACTURING:
        me, te = 0, 0
    te_bonus = config["te_bonus"]
    type_name = lambda t: sde.types[t]["typeName"] if t in sde.types else str(t)
    build_all = getattr(args, "build_all", False)

    jobs = []
    demand = {}   # buildable items needed (build-all mode)
    built = {}    # units produced per item (excluding the root product)

    def add_jobs(job_bp, job_act, runs, count, job_me, job_te):
        seconds = sde.times.get((job_bp, job_act), 0)
        parts = split_runs(runs, seconds, job_te, te_bonus, config["split_days"]) if build_all else [(runs, 1)]
        for part_runs, part_count in parts:
            total = part_count * count
            jobs.append((type_name(job_bp), part_runs, job_days(seconds, part_runs, job_te, te_bonus), total))
            for mat_id, qty in sde.materials.get((job_bp, job_act), []):
                amount = job_material_amount(qty, part_runs, job_me) * total
                if build_all and sde.is_buildable(mat_id):
                    demand[mat_id] = demand.get(mat_id, 0) + amount
                else:
                    purchases[mat_id] = purchases.get(mat_id, 0) + amount

    def build_item(tid, units, for_target):
        """Schedule jobs producing at least `units` of tid; returns units produced."""
        c_bp, c_act, c_qty = product_recipe(sde, tid)
        runs = -(-units // c_qty)
        if c_act != MANUFACTURING or is_t1_capital(sde, tid):
            c_me, c_te = 0, 0
        elif for_target and inventable(sde, tid):
            inv_spec = BuildSpec(type_name(tid), runs, 1, decryptor=DECRYPTOR_BY_NAME["none"], invented=True)
            c_me, c_te = plan_invention(sde, inv_spec, c_bp, config, purchases)
        else:
            c_me, c_te = config["component_me"], config["component_te"]
        add_jobs(c_bp, c_act, runs, 1, c_me, c_te)
        return runs * c_qty

    try:
        add_jobs(bp, act, spec.runs, spec.count, me, te)
        if build_all:
            roots = [prod] + sorted(t for t in targets if sde.is_buildable(t))
            for tid in build_order(sde, roots):
                need = demand.get(tid, 0) if tid != prod else 0
                have = stock.get(tid, 0)
                missing = max(0, need - have) + max(0, targets.get(tid, 0) - max(0, have - need))
                if missing > 0:
                    built[tid] = build_item(tid, missing, tid in targets)
        else:
            for tid in sorted(t for t in targets if sde.is_buildable(t) and t != prod):
                have = stock.get(tid, 0) - purchases.get(tid, 0)
                missing = targets[tid] - max(0, have)
                if missing > 0:
                    built[tid] = build_item(tid, missing, True)
    except (KeyError, ValueError) as exc:
        print(f"Error: {exc.args[0] if exc.args else exc}", file=sys.stderr)
        return 1
    jobs.sort(key=lambda j: (j[0], j[1], j[3], j[2]))

    mat_rows = []
    for t in set(purchases) | set(demand) | set(built) | set(targets):
        if t == prod and t not in purchases:
            continue
        start = stock.get(t, 0)
        need = purchases.get(t, 0) + demand.get(t, 0)
        made = built.get(t, 0)
        if t in built or t in demand:
            buy = 0
        else:
            buy = max(0, need + targets.get(t, 0) - start)
        end = start + made + buy - need
        if not (need > 0 or made > 0 or buy > 0):
            continue
        if buy > 0 or end > 0 or start > 0:
            mat_rows.append((type_name(t), buy, type_volume(sde, t) * buy, start, end))
    mat_rows.sort(key=lambda r: r[0])

    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "materials.csv", "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        for name, qty, vol, start, end in mat_rows:
            writer.writerow([name, qty, format_volume(vol), start, end])
    with open(out / "jobs.csv", "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["name", "runs", "days", "count"])
        for name, runs, d, count in jobs:
            writer.writerow([name, runs, d, count])
    return 0


def skill_level(value):
    level = int(value)
    if not 1 <= level <= 5:
        raise argparse.ArgumentTypeError("skill must be an integer between 1 and 5")
    return level


def material_efficiency(value):
    try:
        level = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("material efficiency must be an integer between 0 and 10")
    if not 0 <= level <= 10:
        raise argparse.ArgumentTypeError("material efficiency must be an integer between 0 and 10")
    return level


def time_efficiency(value):
    try:
        level = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("time efficiency must be an even integer between 0 and 20")
    if not 0 <= level <= 20 or level % 2:
        raise argparse.ArgumentTypeError("time efficiency must be an even integer between 0 and 20")
    return level


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command", required=True)
    p_recipe = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p_recipe.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p_recipe.add_argument("--sde", required=True, help="Path to the SDE directory")
    p_recipe.add_argument("--material-efficiency", "-me", type=material_efficiency, default=0,
                          help="Material efficiency of the blueprint (0-10)")
    p_recipe.add_argument("--time-efficiency", "-te", type=time_efficiency, default=0,
                          help="Time efficiency of the blueprint (even, 0-20)")
    p_recipe.add_argument("--display-waste", "-waste", action="store_true",
                          help="Show material waste compared to max ME")
    p_recipe.set_defaults(func=cmd_recipe)
    p_inv = sub.add_parser("invention", help="Plan invention / reverse engineering for a product or blueprint")
    p_inv.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p_inv.add_argument("--sde", required=True, help="Path to the SDE directory")
    p_inv.add_argument("--skill", type=skill_level, default=5, help="Level for all relevant skills (1-5)")
    p_inv.set_defaults(func=cmd_invention)
    p_plan = sub.add_parser("plan", help="Create a build plan (materials.csv, jobs.csv) for an item")
    p_plan.add_argument("build", nargs="+", help="Build string, e.g. 'Barrage L 10 None x10'")
    p_plan.add_argument("--config", required=True, help="YAML build config file")
    p_plan.add_argument("--sde", required=True, help="Path to the SDE directory")
    p_plan.add_argument("--output", required=True, help="Output directory")
    p_plan.add_argument("--build-all", action="store_true", help="Also build every buildable component in the tree")
    p_plan.add_argument("--stocks", help="Text file of items on hand: '{Item Name} {Quantity} ...'")
    p_plan.add_argument("--targets", help="Text file of stock levels to maintain: '{Item Name} {Quantity} ...'")
    p_plan.set_defaults(func=cmd_plan)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
