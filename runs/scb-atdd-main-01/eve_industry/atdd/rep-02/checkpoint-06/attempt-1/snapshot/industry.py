#!/usr/bin/env python3
"""EVE Online industry helper built on the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import math
import os
import sys
from fractions import Fraction

MANUFACTURING = 1
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {"Tech I", "Tech II", "Tech III"}
REVERSE_ENGINEERING = 7
INVENTION = 8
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
# relic quality prefix -> (base chance, base runs), in display order
RELIC_BASELINES = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]
BASE_ME = 2
BASE_TE = 4


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if not os.path.isfile(path):
        return []
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def to_int(value, default=None):
    if value is None:
        return default
    value = value.strip()
    if value in ("", "None"):
        return default
    try:
        return int(value)
    except ValueError:
        try:
            return int(float(value))
        except ValueError:
            return default


def to_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def load_ship_volumes(sde):
    """Parse the flat ``group name: volume`` mapping in ship_volumes.yaml."""
    path = os.path.join(sde, "ship_volumes.yaml")
    volumes = {}
    if not os.path.isfile(path):
        return volumes
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split(" #", 1)[0].strip()
            if not line or line.startswith("#") or line == "---" or ":" not in line:
                continue
            key, _, value = line.rpartition(":")
            key = key.strip()
            if len(key) >= 2 and key[0] == key[-1] and key[0] in "'\"":
                key = key[1:-1]
            value = value.strip().strip("'\"")
            try:
                volumes[key] = float(value)
            except ValueError:
                continue
    return volumes


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(row.get("typeID"))
            if tid is None:
                continue
            self.types[tid] = row
            if to_int(row.get("published"), 0) == 1:
                name = row.get("typeName", "")
                if name not in self.name_to_id or tid < self.name_to_id[name]:
                    self.name_to_id[name] = tid

        self.groups = {to_int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {
            to_int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")
        }
        self.market_groups = {
            to_int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_types = {
            to_int(r["typeID"]): to_int(r.get("metaGroupID"))
            for r in read_csv(path, "invMetaTypes.csv.bz2")
        }
        self.meta_groups = {
            to_int(r["metaGroupID"]): r.get("metaGroupName", "")
            for r in read_csv(path, "invMetaGroups.csv.bz2")
        }

        # (blueprintID, activityID) -> (productID, quantity)
        self.products = {}
        # productID -> list of (blueprintID, activityID)
        self.producers = {}
        # inventedBlueprintID -> list of (sourceID, activityID, runs)
        self.invention_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(r.get("activityID"))
            bp = to_int(r.get("typeID"))
            prod = to_int(r.get("productTypeID"))
            qty = to_int(r.get("quantity"), 1)
            if act in INVENTION_ACTIVITIES:
                self.invention_sources.setdefault(prod, []).append((bp, act, qty))
                continue
            if act not in BUILD_ACTIVITIES:
                continue
            self.products.setdefault((bp, act), (prod, qty))
            self.producers.setdefault(prod, []).append((bp, act))

        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.times[(to_int(r.get("typeID")), to_int(r.get("activityID")))] = to_int(
                r.get("time"), 0
            )

        self.materials = {}
        self.invention_materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            key = (to_int(r.get("typeID")), to_int(r.get("activityID")))
            if key[1] in INVENTION_ACTIVITIES:
                self.invention_materials.setdefault(key, []).append(
                    (to_int(r.get("materialTypeID")), to_int(r.get("quantity"), 0))
                )
                continue
            if key[1] not in BUILD_ACTIVITIES:
                continue
            self.materials.setdefault(key, []).append(
                (to_int(r.get("materialTypeID")), to_int(r.get("quantity"), 0))
            )

        # (sourceID, activityID, productID) -> probability
        self.probabilities = {}
        for r in read_csv(path, "industryActivityProbabilities.csv.bz2"):
            key = (
                to_int(r.get("typeID")),
                to_int(r.get("activityID")),
                to_int(r.get("productTypeID")),
            )
            self.probabilities[key] = to_float(r.get("probability"))

        # (typeID, activityID) -> list of (skillID, level)
        self.skills = {}
        for r in read_csv(path, "industryActivitySkills.csv.bz2"):
            key = (to_int(r.get("typeID")), to_int(r.get("activityID")))
            self.skills.setdefault(key, []).append(
                (to_int(r.get("skillID")), to_int(r.get("level"), 0))
            )

        self.ship_volumes = load_ship_volumes(path)

    # -- helpers ---------------------------------------------------------
    def is_published(self, tid):
        row = self.types.get(tid)
        return row is not None and to_int(row.get("published"), 0) == 1

    def blueprint_usable(self, bp):
        # A blueprint is usable unless it is known and explicitly unpublished.
        row = self.types.get(bp)
        return row is None or to_int(row.get("published"), 0) == 1

    def type_name(self, tid):
        row = self.types.get(tid)
        return row.get("typeName", str(tid)) if row else str(tid)

    def blueprint_activities(self, bp):
        return [act for act in BUILD_ACTIVITIES if (bp, act) in self.products]

    def recipe_for_product(self, prod):
        candidates = [
            (bp, act)
            for bp, act in self.producers.get(prod, [])
            if self.blueprint_usable(bp)
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda c: (not self.is_published(c[0]), c[1], c[0]))
        return candidates[0]

    def is_buildable(self, tid):
        return self.recipe_for_product(tid) is not None

    def resolve(self, name):
        """Return (blueprintID, activityID, productID) for a name, or None."""
        tid = self.name_to_id.get(name)
        if tid is None:
            return None
        acts = self.blueprint_activities(tid)
        if acts:
            act = acts[0]
            prod = self.products[(tid, act)][0]
            if self.is_published(prod):
                return tid, act, prod
        recipe = self.recipe_for_product(tid)
        if recipe is None:
            return None
        return recipe[0], recipe[1], tid

    def group_info(self, tid):
        row = self.types[tid]
        group = self.groups.get(to_int(row.get("groupID")), {})
        category = self.categories.get(to_int(group.get("categoryID")), {})
        return category.get("categoryName", ""), group.get("groupName", "")

    def market_path(self, tid):
        mg = to_int(self.types[tid].get("marketGroupID"))
        names = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            names.append(row.get("marketGroupName", ""))
            mg = to_int(row.get("parentGroupID"))
        if not names:
            return "None"
        return " > ".join(reversed(names))

    def tech_level(self, tid):
        name = self.meta_groups.get(self.meta_types.get(tid))
        return name if name in TECH_LEVELS else "Tech I"

    def volume(self, tid):
        category, group = self.group_info(tid)
        if category == "Ship" and group in self.ship_volumes:
            return self.ship_volumes[group], True
        return to_float(self.types[tid].get("volume")), category == "Ship"


def format_volume(value, is_ship):
    if is_ship:
        return f"{value:.2f}"
    text = f"{value:.10f}".rstrip("0")
    if text.endswith("."):
        text += "0"
    return text


def render_table(rows, waste=False):
    if waste:
        header = ("Item", "Quantity", "Waste", "Buildable")
    else:
        header = ("Item", "Quantity", "Buildable")
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) for i in range(len(header))]

    def line(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    seps = [":" + "-" * w + ":" for w in widths[:-1]] + ["-" * (widths[-1] + 1) + ":"]
    return [line(header), "|" + "|".join(seps) + "|"] + [line(r) for r in rows]


def material_amount(quantity, me, runs=1):
    """ceil(max(1, quantity * (1 - ME/100) * runs)) using exact integer arithmetic."""
    if quantity <= 0:
        return 0
    return max(1, -(-(quantity * (100 - me) * runs) // 100))


def run_minutes(seconds, te):
    """Run time in whole minutes (rounded up) after applying time efficiency."""
    return -(-(seconds * (100 - te)) // 6000)


def cmd_recipe(args):
    if not os.path.isdir(args.sde):
        print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"error: no published product or blueprint named {args.name!r}", file=sys.stderr)
        return 1
    bp, act, prod = resolved
    _, qty = sde.products[(bp, act)]
    category, group = sde.group_info(prod)
    volume, is_ship = sde.volume(prod)
    seconds = sde.times.get((bp, act), 0)
    minutes = run_minutes(seconds, args.time_efficiency)
    me = args.material_efficiency if act == MANUFACTURING else 0

    rows = []
    for mat, mqty in sde.materials.get((bp, act), []):
        amount = material_amount(mqty, me)
        cells = [sde.type_name(mat), str(amount)]
        if args.display_waste:
            cells.append(str(max(0, material_amount(mqty, 0) - amount)))
        cells.append("Yes" if sde.is_buildable(mat) else "No")
        rows.append(tuple(cells))
    rows.sort(key=lambda r: (r[0].casefold(), r[0]))

    out = [
        f"ITEM: {sde.type_name(prod)} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {format_volume(volume, is_ship)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    out.extend(render_table(rows, args.display_waste))
    print("\n".join(out))
    return 0


def relic_baseline(name):
    for rank, (prefix, chance, runs) in enumerate(RELIC_BASELINES):
        if name.startswith(prefix):
            return rank, chance, runs
    return None


def percent_text(probability):
    return f"{probability * 100:.2f}"


def success_chance(base, sciences, encryption, skill, multiplier):
    # Sum each required science skill's contribution individually, in formula order.
    factor = 1
    for _ in range(sciences):
        factor += skill / 30
    if encryption:
        factor += skill / 40
    return min(1.0, max(0.0, base * factor * (1 + multiplier / 100)))


def sorted_names(names):
    return sorted(names, key=lambda n: (n.casefold(), n))


def cmd_invention(args):
    if not os.path.isdir(args.sde):
        print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"error: no published product or blueprint named {args.name!r}", file=sys.stderr)
        return 1
    bp, _, prod = resolved
    sources = [
        s for s in sde.invention_sources.get(bp, []) if sde.blueprint_usable(s[0])
    ]
    if not sources:
        print(f"error: {sde.type_name(prod)!r} cannot be invented", file=sys.stderr)
        return 1
    sources.sort(key=lambda s: (not sde.is_published(s[0]), s[1] != INVENTION, s[0]))

    tech = sde.tech_level(prod)
    relic_sources = []
    for src, act, qty in sources:
        info = relic_baseline(sde.type_name(src))
        if info is not None:
            relic_sources.append((info, src, act, qty))
    # Relic-based (Tech III) layout whenever the item is reverse engineered from relics.
    is_t3 = bool(relic_sources) and tech != "Tech II"
    if is_t3:
        relic_sources.sort(key=lambda r: (r[0][0], sde.type_name(r[1]).casefold(), r[1]))
        primary = (relic_sources[0][1], relic_sources[0][2])
    else:
        primary = (sources[0][0], sources[0][1])

    mats = sde.invention_materials.get(primary, [])
    datacores = sorted_names({sde.type_name(m) for m, _ in mats})
    per_run = max((q for _, q in mats), default=0)
    skill_rows = sde.skills.get(primary, [])
    skill_names = sorted_names({sde.type_name(s) for s, _ in skill_rows})
    encryption = [n for n in skill_names if "Encryption" in n]
    sciences = len(skill_names) - len(encryption)
    minutes = math.ceil(sde.times.get(primary, 0) / 60)
    level = args.skill

    category, group = sde.group_info(prod)
    out = [
        f"ITEM: {sde.type_name(prod)} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        out.append(f"Base: {sde.type_name(primary[0])} ({primary[0]})")
    out += [
        f"Datacores: {', '.join(datacores)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]

    def row_cells(base, runs):
        for name, mult, d_runs, d_me, d_te in DECRYPTORS:
            p = success_chance(base, sciences, bool(encryption), level, mult)
            yield name, percent_text(p), runs + d_runs, BASE_ME + d_me, BASE_TE + d_te

    if is_t3:
        out.append("| Invented From                | Decryptor                       "
                   "| Probability | Runs | ME | TE |")
        out.append("|------------------------------|---------------------------------"
                   "|-------------|------|----|----|")
        for (_, chance, runs), src, _, _ in relic_sources:
            relic = sde.type_name(src)
            for name, prob, r, me, te in row_cells(chance, runs):
                out.append(f"| {relic:<29}| {name:<32}| {prob:<12}| {r:<5}| {me:<3}| {te:<3}|")
    else:
        src, act, runs = sources[0]
        base = sde.probabilities.get((src, act, bp), 0.0)
        out.append("| Decryptor                       | Probability | Runs | ME | TE |")
        out.append("|---------------------------------|-------------|------|----|----|")
        for name, prob, r, me, te in row_cells(base, runs):
            out.append(f"| {name:<32}| {prob:<12}| {r:<5}| {me:<3}| {te:<3}|")
    print("\n".join(out))
    return 0


# ---------------------------------------------------------------- plan

def _config_value(value):
    value = value.strip().strip("'\"")
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def load_config(path):
    """Parse the simple (optionally one-level nested) ``key: value`` YAML config."""
    config = {"te_bonus": 0, "invention_skill": 5}
    parent = None
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].rstrip()
            stripped = line.strip()
            if not stripped or stripped == "---" or ":" not in stripped:
                continue
            key, _, value = stripped.partition(":")
            key = key.strip()
            if line[:1] in (" ", "\t") and parent is not None:
                if value.strip():
                    config[parent][key] = _config_value(value)
                continue
            if not value.strip():
                config[key] = {}
                parent = key
                continue
            parent = None
            config[key] = _config_value(value)
    return config


def config_number(config, key, default, cast=int):
    try:
        return cast(float(config.get(key, default)))
    except (TypeError, ValueError):
        return cast(default)


CAPITAL_GROUPS = {
    "Capital Industrial Ship", "Carrier", "Dreadnought", "Lancer Dreadnought",
    "Force Auxiliary", "Freighter", "Jump Freighter", "Supercarrier", "Titan",
    "Industrial Command Ship",
}


def split_runs(runs, days_per_run, split_days):
    """Split a job of ``runs`` into a list of (runs, count) pieces."""
    # Exact arithmetic; a job reaching the threshold exactly is split as well
    # (the spec's 30 x 0.1-day Fernite Carbide job splits at split_days 3).
    days_per_run = Fraction(days_per_run)
    split_days = Fraction(str(split_days))
    if runs <= 1 or days_per_run <= 0 or runs * days_per_run < split_days:
        return [(runs, 1)]
    max_runs = max(1, math.ceil(split_days / days_per_run) - 1)
    if runs <= max_runs:
        return [(runs, 1)]
    t = -(-runs // max_runs)
    b, x = runs // t, runs % t
    if b + 1 == max_runs and x > t / 2 and runs // (t + 1) + 1 < max_runs:
        t += 1
        b, x = runs // t, runs % t
    pieces = []
    if x:
        pieces.append((b + 1, x))
    if t - x:
        pieces.append((b, t - x))
    return pieces


def decryptor_by_name(name):
    for entry in DECRYPTORS:
        if entry[0].casefold() == name.casefold():
            return entry
    return None


def _is_int(token):
    try:
        int(token)
        return True
    except ValueError:
        return False


def parse_build(sde, text):
    """Return a dict describing the build string, or raise ValueError."""
    tokens = text.split()
    jobs = 1
    if tokens and len(tokens[-1]) > 1 and tokens[-1][0] in "xX" and _is_int(tokens[-1][1:]):
        jobs = int(tokens.pop()[1:])
    for i in range(len(tokens), 0, -1):
        name = " ".join(tokens[:i])
        resolved = sde.resolve(name)
        if resolved is None:
            continue
        rest = tokens[i:]
        base = {"resolved": resolved, "jobs": jobs, "runs": 1, "me": 0, "te": 0,
                "decryptor": None, "relic": None, "invent": False}
        if not rest:
            return base
        if not _is_int(rest[0]):
            continue
        base["runs"] = int(rest[0])
        rest = rest[1:]
        if not rest:
            return base
        if len(rest) == 2 and all(_is_int(t) for t in rest):
            base["me"], base["te"] = int(rest[0]), int(rest[1])
            return base
        for j in range(len(rest), 0, -1):
            dec = decryptor_by_name(" ".join(rest[:j]))
            if dec is None:
                continue
            relic = " ".join(rest[j:])
            if relic and relic not in sde.name_to_id:
                continue
            base.update(invent=True, decryptor=dec, relic=relic or None)
            return base
    raise ValueError(f"cannot parse build string: {text!r}")


def plan_invention(sde, build, skill):
    """Return (blueprint runs, ME, TE, success chance, source key, relic id)."""
    bp = build["resolved"][0]
    sources = [s for s in sde.invention_sources.get(bp, []) if sde.blueprint_usable(s[0])]
    if not sources:
        raise ValueError(f"{sde.type_name(build['resolved'][2])!r} cannot be invented")
    _, mult, d_runs, d_me, d_te = build["decryptor"]
    relic_id = None
    if build["relic"]:
        matches = [s for s in sources if sde.type_name(s[0]) == build["relic"]]
        if not matches:
            raise ValueError(f"{build['relic']!r} is not a valid relic for this item")
        src, act, qty = matches[0]
        relic_id = src
        info = relic_baseline(build["relic"])
        base, runs = (info[1], info[2]) if info else (
            sde.probabilities.get((src, act, bp), 0.0), qty)
    else:
        sources.sort(key=lambda s: (not sde.is_published(s[0]), s[1] != INVENTION, s[0]))
        src, act, runs = sources[0]
        base = sde.probabilities.get((src, act, bp), 0.0)
    skill_names = {sde.type_name(s) for s, _ in sde.skills.get((src, act), [])}
    encryption = [n for n in skill_names if "Encryption" in n]
    sciences = len(skill_names) - len(encryption)
    chance = success_chance(base, sciences, bool(encryption), skill, mult)
    return runs + d_runs, BASE_ME + d_me, BASE_TE + d_te, chance, (src, act), relic_id


def is_t1_capital(sde, tid):
    category, group = sde.group_info(tid)
    return category == "Ship" and group in CAPITAL_GROUPS and sde.tech_level(tid) == "Tech I"


def component_order(sde, roots):
    """Buildable items reachable from ``roots``, consumers before their inputs."""
    post = []
    state = {}

    def visit(tid):
        if state.get(tid):
            return
        state[tid] = 1
        recipe = sde.recipe_for_product(tid)
        if recipe is None:
            state[tid] = 2
            return
        for mat, _ in sorted(sde.materials.get(recipe, [])):
            visit(mat)
        state[tid] = 2
        post.append(tid)

    for root in sorted(roots):
        visit(root)
    return list(reversed(post))


def is_inventable(sde, bp):
    return any(sde.blueprint_usable(s[0]) for s in sde.invention_sources.get(bp, []))


def _quantity(token):
    token = token.replace(",", "").replace("_", "")
    if token.isdigit():
        return int(token)
    return None


def load_item_list(sde, path):
    """Parse ``{Item Name} {Quantity} [anything]`` lines into {typeID: quantity}."""
    items = {}
    with open(path, encoding="utf-8-sig") as fh:
        for raw in fh:
            tokens = raw.split()
            if not tokens:
                continue
            found = None
            for i in range(len(tokens) - 1, 0, -1):
                qty = _quantity(tokens[i])
                if qty is None:
                    continue
                tid = sde.name_to_id.get(" ".join(tokens[:i]))
                if tid is not None:
                    found = (tid, qty)
                    break
            if found is None:
                continue
            tid, qty = found
            items[tid] = items.get(tid, 0) + qty
    return items


def volume_text(value):
    return repr(float(round(value, 6)))


def cmd_plan(args):
    if not os.path.isdir(args.sde):
        print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    try:
        config = load_config(args.config)
    except OSError as exc:
        print(f"error: cannot read config: {exc}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    try:
        build = parse_build(sde, args.build)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    bp, act, prod = build["resolved"]
    runs, jobs = build["runs"], build["jobs"]
    if runs < 1 or jobs < 1:
        print("error: runs and job count must be positive", file=sys.stderr)
        return 1
    te_bonus = int(config.get("te_bonus", 0))
    skill = int(config.get("invention_skill", 5))
    buy = {}

    def add(tid, amount):
        buy[tid] = buy.get(tid, 0) + amount

    me, te = build["me"], build["te"]
    if build["invent"]:
        try:
            bpc_runs, me, te, chance, key, relic_id = plan_invention(sde, build, skill)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if chance <= 0:
            print("error: invention success chance is zero", file=sys.stderr)
            return 1
        jobs_per_bpc = bpc_runs // runs
        if jobs_per_bpc >= 1:
            bpcs = -(-jobs // jobs_per_bpc)
        else:
            bpcs = jobs * -(-runs // bpc_runs)
        attempts = math.ceil(round(bpcs / chance, 9))
        for mat, qty in sde.invention_materials.get(key, []):
            add(mat, qty * attempts)
        if build["decryptor"][0] != "None":
            add(sde.name_to_id[build["decryptor"][0]], attempts)
        if relic_id is not None and not any(m == relic_id for m, _ in
                                            sde.invention_materials.get(key, [])):
            add(relic_id, attempts)
    split_days = min(30.0, config_number(config, "split_days", 3.0, float))
    defaults = config.get("component_bpo_defaults")
    if not isinstance(defaults, dict):
        defaults = {}
    comp_me = config_number(defaults, "me", 10)
    comp_te = config_number(defaults, "te", 20)
    job_counts = {}

    def schedule(bp_id, act_id, total_runs, count, me_val, te_val, demand):
        """Split, record jobs and add per-job materials to ``demand``."""
        me_val = me_val if act_id == MANUFACTURING else 0
        seconds = sde.times.get((bp_id, act_id), 0)
        per_run = Fraction(seconds * (100 - te_val) * (100 - te_bonus), 10000 * 86400)
        name = sde.type_name(bp_id)
        for piece, n in split_runs(total_runs, per_run, split_days):
            days = seconds * (100 - te_val) * (100 - te_bonus) * piece / (10000 * 86400)
            key = (name, piece, round(days, 2))
            job_counts[key] = job_counts.get(key, 0) + n * count
            for mat, qty in sde.materials.get((bp_id, act_id), []):
                per_job = max(piece, material_amount(qty, me_val, piece)) if qty > 0 else 0
                demand(mat, per_job * n * count)

    schedule(bp, act, runs, jobs, me, te, add)

    try:
        stocks = load_item_list(sde, args.stocks) if getattr(args, "stocks", None) else {}
        targets = load_item_list(sde, args.targets) if getattr(args, "targets", None) else {}
    except OSError as exc:
        print(f"error: cannot read item list: {exc}", file=sys.stderr)
        return 2

    # ``buy`` now holds what the jobs so far consume.
    consumed = buy
    need = dict(consumed)
    for tid, qty in targets.items():
        need[tid] = need.get(tid, 0) + qty
    produced = {}

    if getattr(args, "build_all", False):
        order = component_order(sde, list(need))
    else:
        buildable_targets = [t for t in targets if sde.is_buildable(t)]
        order = [t for t in component_order(sde, buildable_targets) if t in targets]

    def demand(tid, amount):
        consumed[tid] = consumed.get(tid, 0) + amount
        need[tid] = need.get(tid, 0) + amount

    for tid in order:
        required = need.get(tid, 0) - stocks.get(tid, 0)
        if required <= 0:
            continue
        c_bp, c_act = sde.recipe_for_product(tid)
        out_qty = max(1, sde.products[(c_bp, c_act)][1])
        n_runs = -(-required // out_qty)
        if tid in targets and c_act == MANUFACTURING and is_inventable(sde, c_bp):
            target_build = {"resolved": (c_bp, c_act, tid), "decryptor": DECRYPTORS[0],
                            "relic": None}
            try:
                bpc_runs, i_me, i_te, chance, key, _ = plan_invention(sde, target_build, skill)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            if chance <= 0 or bpc_runs <= 0:
                print("error: invention success chance is zero", file=sys.stderr)
                return 1
            bpcs = -(-n_runs // bpc_runs)
            attempts = math.ceil(round(bpcs / chance, 9))
            for mat, qty in sde.invention_materials.get(key, []):
                demand(mat, qty * attempts)
            full, rem = divmod(n_runs, bpc_runs)
            if full:
                schedule(c_bp, c_act, bpc_runs, full, i_me, i_te, demand)
            if rem:
                schedule(c_bp, c_act, rem, 1, i_me, i_te, demand)
        else:
            if c_act == MANUFACTURING and is_t1_capital(sde, tid):
                c_me, c_te = 0, 0
            elif c_act == MANUFACTURING:
                c_me, c_te = comp_me, comp_te
            else:
                c_me, c_te = 0, 0
            schedule(c_bp, c_act, n_runs, 1, c_me, c_te, demand)
        produced[tid] = produced.get(tid, 0) + n_runs * out_qty

    job_rows = [(name, r, d, c) for (name, r, d), c in job_counts.items()]
    job_rows.sort(key=lambda r: (r[0], r[1], r[3], r[2]))

    os.makedirs(args.output, exist_ok=True)
    rows = []
    for tid in set(need) | set(produced):
        used = consumed.get(tid, 0)
        made = produced.get(tid, 0)
        start = stocks.get(tid, 0)
        amount = max(0, need.get(tid, 0) - start - made)
        if used <= 0 and made <= 0 and amount <= 0:
            continue  # not involved in the plan (e.g. target already in stock)
        end = start + made + amount - used
        if amount <= 0 and end <= 0 and start <= 0:
            continue
        volume, _ = sde.volume(tid) if tid in sde.types else (0.0, False)
        rows.append((sde.type_name(tid), amount, volume_text(amount * volume), start, end))
    rows.sort(key=lambda r: r[0])
    with open(os.path.join(args.output, "materials.csv"), "w", encoding="utf-8",
              newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        writer.writerows(rows)
    with open(os.path.join(args.output, "jobs.csv"), "w", encoding="utf-8",
              newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["name", "runs", "days", "count"])
        for name, r, d, c in job_rows:
            writer.writerow([name, r, repr(float(d)), c])
    return 0


def skill_level(value):
    try:
        level = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid skill level: {value!r}")
    if not 1 <= level <= 5:
        raise argparse.ArgumentTypeError("skill level must be between 1 and 5")
    return level


def _int_arg(value, what):
    try:
        return int(value.strip())
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid {what}: {value!r}")


def material_efficiency(value):
    me = _int_arg(value, "material efficiency")
    if not 0 <= me <= 10:
        raise argparse.ArgumentTypeError("material efficiency must be an integer in [0, 10]")
    return me


def time_efficiency(value):
    te = _int_arg(value, "time efficiency")
    if not 0 <= te <= 20 or te % 2:
        raise argparse.ArgumentTypeError("time efficiency must be an even integer in [0, 20]")
    return te


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact typeName of a product or its blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--material-efficiency", "-me", type=material_efficiency, default=0,
                   help="Material efficiency 0-10 (manufacturing only, default 0)")
    p.add_argument("--time-efficiency", "-te", type=time_efficiency, default=0,
                   help="Time efficiency, even integer 0-20 (default 0)")
    p.add_argument("--display-waste", "-waste", action="store_true",
                   help="Show material waste caused by ME below the maximum")
    p.set_defaults(func=cmd_recipe)
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", help="Exact typeName of a T2/T3 product or its blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--skill", type=skill_level, default=5, help="Skill level 1-5 (default 5)")
    p.set_defaults(func=cmd_invention)
    p = sub.add_parser("plan", help="Create a build plan (materials.csv, jobs.csv)")
    p.add_argument("build", help="Build string, e.g. 'Barrage L 10 None x10'")
    p.add_argument("--config", required=True, help="YAML build config file")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--output", required=True, help="Output directory")
    p.add_argument("--build-all", action="store_true",
                   help="Also build every buildable component in the tree")
    p.add_argument("--stocks", help="Text file of items on hand: '{Item Name} {Quantity}'")
    p.add_argument("--targets", help="Text file of stock levels to maintain")
    p.set_defaults(func=cmd_plan)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
