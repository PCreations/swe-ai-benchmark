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
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (REVERSE_ENGINEERING, INVENTION)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {1: "Tech I", 2: "Tech II", 14: "Tech III"}
SHIP_CATEGORY = "Ship"


# ------------------------------------------------------------------ loading

def read_csv(sde, name):
    path = os.path.join(sde, name)
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


def to_int(value):
    if value in (None, "", "None"):
        return None
    try:
        return int(value)
    except ValueError:
        return int(float(value))


def load_simple_yaml(path):
    """Load a flat `key: value` YAML mapping (falls back to PyYAML if present)."""
    try:
        import yaml  # type: ignore

        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        pass
    result = {}
    parent, parent_indent = None, -1
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            indent = len(line) - len(line.lstrip())
            key, _, value = line.strip().rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            if parent is not None and indent > parent_indent:
                target = result[parent]
            else:
                parent, target = None, result
            if value == "":
                result[key] = {}
                parent, parent_indent = key, indent
                continue
            try:
                target[key] = float(value)
            except ValueError:
                target[key] = value
    return result


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            if row.get("published") != "1":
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
        self.meta_types = {
            int(r["typeID"]): to_int(r["metaGroupID"])
            for r in read_csv(path, "invMetaTypes.csv.bz2")
        }
        self.meta_groups = {
            int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(path, "invMetaGroups.csv.bz2")
        }

        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.times[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        # blueprint -> (activity, product, qty); product -> [(blueprint, activity)]
        self.bp_products = {}
        self.product_bps = {}
        # invented blueprint -> [(source type, activity, runs)]
        self.invention_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            if act in INVENTION_ACTIVITIES:
                self.invention_sources.setdefault(prod, []).append((bp, act, qty))
                continue
            if act not in ACTIVITY_NAMES:
                continue
            self.bp_products.setdefault(bp, (act, prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in ACTIVITY_NAMES and act not in INVENTION_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), int(r["quantity"]))
            )

        self.probabilities = {}
        for r in read_csv(path, "industryActivityProbabilities.csv.bz2"):
            key = (int(r["typeID"]), int(r["activityID"]), int(r["productTypeID"]))
            self.probabilities[key] = float(r["probability"])

        self.skills = {}
        for r in read_csv(path, "industryActivitySkills.csv.bz2"):
            key = (int(r["typeID"]), int(r["activityID"]))
            self.skills.setdefault(key, []).append((int(r["skillID"]), to_int(r["level"])))

        vol_path = os.path.join(path, "ship_volumes.yaml")
        self.ship_volumes = load_simple_yaml(vol_path) if os.path.exists(vol_path) else {}

    # -------------------------------------------------------------- queries

    def find_blueprint_for_product(self, product_id):
        candidates = self.product_bps.get(product_id, [])
        published = [c for c in candidates if c[0] in self.types]
        pool = published or candidates
        if not pool:
            return None
        return sorted(pool)[0]

    def resolve(self, name):
        """Return (blueprint_id, activity, product_id, qty) for a product/blueprint name."""
        tid = self.name_to_id.get(name)
        if tid is None:
            return None
        if tid in self.bp_products:
            act, prod, qty = self.bp_products[tid]
            return tid, act, prod, qty
        found = self.find_blueprint_for_product(tid)
        if found is None:
            return None
        bp, act = found
        _, prod, qty = self.bp_products[bp]
        return bp, act, prod, qty

    def is_buildable(self, type_id):
        return type_id in self.product_bps

    def type_name(self, type_id):
        row = self.types.get(type_id)
        if row is not None:
            return row["typeName"]
        return str(type_id)

    def group_and_category(self, type_id):
        group = self.groups.get(int(self.types[type_id]["groupID"]))
        if group is None:
            return "Unknown", "Unknown"
        cat = self.categories.get(int(group["categoryID"]))
        return (cat["categoryName"] if cat else "Unknown"), group["groupName"]

    def market_path(self, type_id):
        mg = to_int(self.types[type_id].get("marketGroupID"))
        if mg is None or mg not in self.market_groups:
            return None
        parts, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            parts.append(row["marketGroupName"])
            mg = to_int(row.get("parentGroupID"))
        return " > ".join(reversed(parts))

    def tech_level(self, type_id):
        meta = self.meta_types.get(type_id)
        if meta in TECH_LEVELS:
            return TECH_LEVELS[meta]
        name = self.meta_groups.get(meta)
        if name in TECH_LEVELS.values():
            return name
        return "Tech I"

    def volume(self, type_id):
        category, group = self.group_and_category(type_id)
        if category == SHIP_CATEGORY and group in self.ship_volumes:
            return format_volume(Decimal(str(self.ship_volumes[group])))
        raw = self.types[type_id].get("volume") or "0"
        try:
            return format_volume(Decimal(raw))
        except InvalidOperation:
            return raw


def format_volume(value):
    """Format with trailing zeros stripped but at least two decimal places."""
    text = format(value.normalize(), "f")
    if "." not in text:
        text += "."
    whole, frac = text.split(".")
    frac = frac.rstrip("0")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{whole}.{frac}"


# ------------------------------------------------------------------ report

def render_table(header, rows):
    widths = [len(h) for h in header]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    # centred columns, last column right-aligned
    aligns = [":{}:"] * (len(header) - 1) + ["{}:"]

    def line(cells):
        return "| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"

    sep = "|" + "|".join(
        aligns[i].format("-" * (widths[i] + 2 - aligns[i].count(":")))
        for i in range(len(header))
    ) + "|"
    return [line(header), sep] + [line(r) for r in rows]


MAX_ME = 10


def me_quantity(per_run, me, runs=1):
    """ceil(max(1, per_run * (1 - ME/100) * runs)) using exact arithmetic."""
    return math.ceil(max(1, Fraction(per_run) * (1 - Fraction(me, 100)) * runs))


def te_seconds(seconds, te):
    return Fraction(seconds) * (1 - Fraction(te, 100))


def recipe_report(sde, name, me=0, te=0, display_waste=False):
    resolved = sde.resolve(name)
    if resolved is None:
        return None
    bp, act, prod, qty = resolved
    if prod not in sde.types:
        return None
    category, group = sde.group_and_category(prod)
    market = sde.market_path(prod)
    seconds = te_seconds(sde.times.get((bp, act), 0), te)
    run_minutes = math.ceil(seconds / 60)

    rows = []
    for mat_id, mat_qty in sde.materials.get((bp, act), []):
        if act == MANUFACTURING:
            needed = me_quantity(mat_qty, me)
            waste = needed - me_quantity(mat_qty, MAX_ME)
        else:
            needed, waste = mat_qty, 0
        row = [sde.type_name(mat_id), str(needed)]
        if display_waste:
            row.append(str(waste))
        row.append("Yes" if sde.is_buildable(mat_id) else "No")
        rows.append(tuple(row))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        f"ITEM: {sde.type_name(prod)} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {market if market is not None else 'None'}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {sde.volume(prod)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {run_minutes}",
    ]
    header = ("Item", "Quantity") + (("Waste",) if display_waste else ()) + ("Buildable",)
    lines += render_table(header, rows)
    return "\n".join(lines)


def cmd_recipe(args):
    sde = SDE(args.sde)
    report = recipe_report(
        sde, args.name, me=args.me, te=args.te, display_waste=args.display_waste
    )
    if report is None:
        print(f"Error: no buildable product or blueprint named {args.name!r}", file=sys.stderr)
        return 1
    print(report)
    return 0


# --------------------------------------------------------------- invention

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
# relic quality -> (base chance, base runs), in display order
RELIC_QUALITIES = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]
BASE_ME, BASE_TE = 2, 4
ENCRYPTION_SUFFIX = "Encryption Methods"


def sorted_decryptors():
    """'None' first, then decryptors alphabetically (case-insensitive)."""
    rest = sorted((d for d in DECRYPTORS if d[0] != "None"), key=lambda d: (d[0].lower(), d[0]))
    return [d for d in DECRYPTORS if d[0] == "None"] + rest


def relic_quality(name):
    """Return (sort index, base chance, base runs) for a relic name, or None."""
    words = name.split()
    for idx, (quality, chance, runs) in enumerate(RELIC_QUALITIES):
        if quality in words:
            return idx, chance, runs
    return None


def skill_multiplier(skill_names, level):
    """1 + sum(science level / 30) + encryption level / 40.

    Science terms are accumulated one by one: the float results (and thus the
    2-decimal rounding of exact .xx5 ties) match the reference examples.
    """
    total = 1.0
    for name in skill_names:
        if not name.endswith(ENCRYPTION_SUFFIX):
            total += level / 30
    for name in skill_names:
        if name.endswith(ENCRYPTION_SUFFIX):
            total += level / 40
    return total


def success_chance(base, skill_mult, decryptor_mult):
    p = base * skill_mult * (1 + decryptor_mult / 100)
    return min(max(p, 0.0), 1.0)


def format_fixed_table(columns, rows):
    """Render a table with `columns` = [(header, min_width)]; cells are ' ' + text.ljust(w)."""
    widths = []
    for i, (header, min_width) in enumerate(columns):
        w = max([min_width, len(header)] + [len(r[i]) for r in rows])
        widths.append(w)

    def line(cells):
        return "|" + "|".join(" " + c.ljust(widths[i]) for i, c in enumerate(cells)) + "|"

    sep = "|" + "|".join("-" * (w + 1) for w in widths) + "|"
    return [line([c[0] for c in columns]), sep] + [line(r) for r in rows]


def resolve_invention_target(sde, name):
    """Return (product_id, manufacturing blueprint id) or None."""
    tid = sde.name_to_id.get(name)
    if tid is None:
        return None
    if tid in sde.bp_products:
        _, prod, _ = sde.bp_products[tid]
    else:
        prod = tid
    if prod not in sde.types:
        return None
    found = sde.find_blueprint_for_product(prod)
    if found is None:
        return None
    bp = found[0]
    if not sde.invention_sources.get(bp):
        return None
    return prod, bp


def activity_requirements(sde, source, act):
    mats = sde.materials.get((source, act), [])
    datacores = sorted((sde.type_name(m) for m, _ in mats), key=lambda n: (n.lower(), n))
    per_run = max((q for _, q in mats), default=0)
    skills = sorted(
        (sde.type_name(s) for s, _ in sde.skills.get((source, act), [])),
        key=lambda n: (n.lower(), n),
    )
    minutes = math.ceil(sde.times.get((source, act), 0) / 60)
    return datacores, per_run, skills, minutes


def invention_report(sde, name, level):
    target = resolve_invention_target(sde, name)
    if target is None:
        return None
    prod, bp = target
    sources = sde.invention_sources[bp]
    tech = sde.tech_level(prod)
    is_t3 = tech == "Tech III" or (
        tech != "Tech II" and all(a == REVERSE_ENGINEERING for _, a, _ in sources)
    )
    if not is_t3:
        tech = "Tech II"

    lines_rows = []
    if is_t3:
        relics = []
        for src, act, _ in sources:
            q = relic_quality(sde.type_name(src))
            if q is not None:
                relics.append((q[0], sde.type_name(src).lower(), src, act, q[1], q[2]))
        if not relics:
            return None
        relics.sort()
        _, _, first, first_act, _, _ = relics[0]
        datacores, per_run, skills, minutes = activity_requirements(sde, first, first_act)
        mult = skill_multiplier(skills, level)
        for _, _, src, act, chance, runs in relics:
            for dname, dprob, druns, dme, dte in sorted_decryptors():
                p = success_chance(chance, mult, dprob)
                lines_rows.append([
                    sde.type_name(src), dname, f"{p * 100:.2f}",
                    str(runs + druns), str(BASE_ME + dme), str(BASE_TE + dte),
                ])
        columns = [("Invented From", 29), ("Decryptor", 32), ("Probability", 12),
                   ("Runs", 5), ("ME", 3), ("TE", 3)]
        base_line = None
    else:
        published = [s for s in sources if s[0] in sde.types] or sources
        src, act, runs = sorted(published)[0]
        datacores, per_run, skills, minutes = activity_requirements(sde, src, act)
        mult = skill_multiplier(skills, level)
        chance = sde.probabilities.get((src, act, bp), 0.0)
        for dname, dprob, druns, dme, dte in sorted_decryptors():
            p = success_chance(chance, mult, dprob)
            lines_rows.append([
                dname, f"{p * 100:.2f}",
                str(runs + druns), str(BASE_ME + dme), str(BASE_TE + dte),
            ])
        columns = [("Decryptor", 32), ("Probability", 12), ("Runs", 5), ("ME", 3), ("TE", 3)]
        base_line = f"Base: {sde.type_name(src)} ({src})"

    category, group = sde.group_and_category(prod)
    market = sde.market_path(prod)
    lines = [
        f"ITEM: {sde.type_name(prod)} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {market if market is not None else 'None'}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if base_line:
        lines.append(base_line)
    lines += [
        f"Datacores: {', '.join(datacores)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skills)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]
    lines += format_fixed_table(columns, lines_rows)
    return "\n".join(lines)


def cmd_invention(args):
    sde = SDE(args.sde)
    report = invention_report(sde, args.name, args.skill)
    if report is None:
        print(f"Error: no inventable product or blueprint named {args.name!r}", file=sys.stderr)
        return 1
    print(report)
    return 0


# -------------------------------------------------------------------- plan

DECRYPTOR_BY_NAME = {d[0]: d for d in DECRYPTORS}
SECONDS_PER_DAY = 86400


class BuildSpec:
    def __init__(self, name, runs, jobs, me=0, te=0, decryptor=None, relic=None,
                 invented=False):
        self.name, self.runs, self.jobs = name, runs, jobs
        self.me, self.te = me, te
        self.decryptor, self.relic, self.invented = decryptor, relic, invented


def _positive_int(token):
    return int(token) if token.isdigit() and int(token) > 0 else None


def _relic_sources(sde, bp):
    return {
        sde.type_name(src): (src, act)
        for src, act, _ in sde.invention_sources.get(bp, [])
        if relic_quality(sde.type_name(src)) is not None
    }


def parse_build_string(sde, text):
    tokens = text.split()
    jobs = 1
    if tokens and tokens[-1][:1] in ("x", "X") and _positive_int(tokens[-1][1:]):
        jobs = int(tokens[-1][1:])
        tokens = tokens[:-1]
    if not tokens:
        raise ValueError("empty build string")

    def manufacturable(name):
        return sde.resolve(name) is not None

    # Normal: name runs me te
    if len(tokens) >= 4 and all(t.isdigit() for t in tokens[-3:]):
        name = " ".join(tokens[:-3])
        runs = _positive_int(tokens[-3])
        if runs and manufacturable(name):
            return BuildSpec(name, runs, jobs, me=int(tokens[-2]), te=int(tokens[-1]))

    # Invention / reverse engineering: name runs decryptor [relic]
    for i in range(1, len(tokens)):
        runs = _positive_int(tokens[i])
        if not runs:
            continue
        name = " ".join(tokens[:i])
        target = resolve_invention_target(sde, name)
        if target is None:
            continue
        rest = tokens[i + 1:]
        for j in range(1, len(rest) + 1):
            dec = " ".join(rest[:j])
            if dec not in DECRYPTOR_BY_NAME:
                continue
            relic = " ".join(rest[j:])
            if not relic:
                return BuildSpec(name, runs, jobs, decryptor=dec, invented=True)
            if relic in _relic_sources(sde, target[1]):
                return BuildSpec(name, runs, jobs, decryptor=dec, relic=relic,
                                 invented=True)

    # Item: name [runs]
    if len(tokens) >= 2 and _positive_int(tokens[-1]):
        name = " ".join(tokens[:-1])
        if manufacturable(name):
            return BuildSpec(name, int(tokens[-1]), jobs)
    name = " ".join(tokens)
    if manufacturable(name):
        return BuildSpec(name, 1, jobs)
    raise ValueError(f"cannot parse build string {text!r}")


def invention_plan(sde, spec, level):
    """Return (me, te, {material id: qty}) for the invention part of a build."""
    prod, bp = resolve_invention_target(sde, spec.name)
    dname, dprob, druns, dme, dte = DECRYPTOR_BY_NAME[spec.decryptor]
    if spec.relic is not None:
        src, act = _relic_sources(sde, bp)[spec.relic]
        quality = relic_quality(spec.relic)
        if quality is None:
            raise ValueError(f"unknown relic quality for {spec.relic!r}")
        _, chance, base_runs = quality
    else:
        relics = _relic_sources(sde, bp)
        sources = [s for s in sde.invention_sources[bp] if sde.type_name(s[0]) not in relics]
        if not sources:
            raise ValueError(f"{spec.name!r} cannot be invented; specify a relic")
        published = [s for s in sources if s[0] in sde.types] or sources
        src, act, base_runs = sorted(published)[0]
        chance = sde.probabilities.get((src, act, bp), 0.0)
    skills = [sde.type_name(s) for s, _ in sde.skills.get((src, act), [])]
    p = success_chance(chance, skill_multiplier(skills, level), dprob)
    if p <= 0:
        raise ValueError("invention success chance is zero")
    max_runs = base_runs + druns
    if spec.runs > max_runs:
        raise ValueError(f"runs per job {spec.runs} exceeds blueprint maximum {max_runs}")
    blueprints = math.ceil(spec.runs * spec.jobs / max_runs)
    attempts = math.ceil(Fraction(blueprints) / Fraction(p))
    mats = {}
    for mat_id, qty in sde.materials.get((src, act), []):
        mats[mat_id] = mats.get(mat_id, 0) + qty * attempts
    if dname != "None":
        dec_id = sde.name_to_id[dname]
        mats[dec_id] = mats.get(dec_id, 0) + attempts
    if spec.relic is not None:
        mats[src] = mats.get(src, 0) + attempts
    return BASE_ME + dme, BASE_TE + dte, mats


def format_buy_volume(qty, type_id, sde):
    value = (Decimal(qty) * Decimal(sde.volume(type_id))).normalize()
    text = format(value, "f")
    return text if "." in text else text + ".0"


def format_days(days):
    return str(round(float(days), 2))


# ------------------------------------------------------------ build all

CAPITAL_GROUPS = {
    "Capital Industrial Ship", "Carrier", "Dreadnought", "Force Auxiliary", "Freighter",
    "Jump Freighter", "Lancer Dreadnought", "Supercarrier", "Titan",
}
DEFAULT_SPLIT_DAYS = 3
MAX_SPLIT_DAYS = 30


def split_runs(runs, days_per_run, split_days):
    """Split a job of `runs` runs into [(runs, count)] so none reaches the day limit.

    A job lasting the limit or longer is split (e.g. a 30-run, 3.0-day reaction
    with a 3-day limit becomes 2 x 15); every resulting job stays strictly below
    the limit.
    """
    days_per_run = Fraction(days_per_run)
    limit = min(Fraction(MAX_SPLIT_DAYS), Fraction(str(split_days)))
    if runs <= 1 or days_per_run <= 0 or days_per_run * runs < limit:
        return [(runs, 1)]
    max_runs = max(1, math.ceil(limit / days_per_run) - 1)
    t = math.ceil(Fraction(runs, max_runs))
    base, extra = divmod(runs, t)
    if (base + 1 == max_runs and extra > Fraction(t, 2)
            and runs // (t + 1) + 1 < max_runs):
        t += 1
        base, extra = divmod(runs, t)
    result = []
    if extra:
        result.append((base + 1, extra))
    if t - extra:
        result.append((base, t - extra))
    return result


def is_t1_capital(sde, type_id):
    if type_id not in sde.types:
        return False
    category, group = sde.group_and_category(type_id)
    return (category == SHIP_CATEGORY and group in CAPITAL_GROUPS
            and sde.tech_level(type_id) == "Tech I")


def _config_number(config, key, default, cast=float):
    value = config.get(key)
    if value in (None, ""):
        return default
    return cast(value)


def parse_stock_file(sde, path):
    """Parse `{Item Name} {Quantity} [anything]` lines into {type id: quantity}."""
    result = {}
    with open(path, encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            tokens = raw.split()
            if not tokens or tokens[0].startswith("#"):
                continue
            candidates = []
            for i in range(1, len(tokens)):
                qty = tokens[i].replace(",", "")
                if qty.isdigit():
                    candidates.append((" ".join(tokens[:i]), int(qty)))
            known = [(n, q) for n, q in candidates if n in sde.name_to_id]
            if not known:
                print(f"Warning: {path}:{lineno}: cannot parse {raw.strip()!r}",
                      file=sys.stderr)
                continue
            name, qty = known[0]
            tid = sde.name_to_id[name]
            result[tid] = result.get(tid, 0) + qty
    return result


def target_invention(sde, prod, runs, level):
    """Invention (no decryptor) for `runs` runs of an inventable product, or None."""
    name = sde.type_name(prod)
    if resolve_invention_target(sde, name) is None:
        return None
    spec = BuildSpec(name, 1, runs, decryptor="None", invented=True)
    try:
        return invention_plan(sde, spec, level)
    except ValueError:
        pass
    _, bp = resolve_invention_target(sde, name)
    relics = sorted(_relic_sources(sde, bp), key=lambda n: (relic_quality(n)[0], n))
    if not relics:
        return None
    spec.relic = relics[0]
    return invention_plan(sde, spec, level)


def plan(sde, spec, config, build_all=False, stocks=None, targets=None):
    """Return (materials rows, job rows) for a build, honouring stocks/targets.

    With `build_all`, every buildable component is built (long jobs split);
    otherwise only the requested item and buildable stock targets are built.
    Stocks are consumed before anything is bought or built; targets are the
    extra stock levels to hold at the end of the plan.
    """
    stocks, targets = dict(stocks or {}), dict(targets or {})
    te_bonus = Fraction(str(config.get("te_bonus", 0) or 0))
    level = int(config.get("invention_skill", 5) or 5)
    split_days = float(_config_number(config, "split_days", DEFAULT_SPLIT_DAYS))
    defaults = config.get("component_bpo_defaults") or {}
    if not isinstance(defaults, dict):
        defaults = {}
    comp_me = int(_config_number(defaults, "me", 10))
    comp_te = int(_config_number(defaults, "te", 20))

    resolved = sde.resolve(spec.name)
    if resolved is None:
        raise ValueError(f"no buildable product named {spec.name!r}")
    root_bp, root_act, root_prod, _ = resolved

    demand, jobs = {}, {}

    def add(store, mat_id, qty):
        store[mat_id] = store.get(mat_id, 0) + qty

    def run_job(bp, act, runs, count, me, te):
        if act != MANUFACTURING:
            me, te = 0, 0
        days_per_run = (Fraction(sde.times.get((bp, act), 0)) * (1 - Fraction(te, 100))
                        * (1 - te_bonus / 100) / SECONDS_PER_DAY)
        pieces = split_runs(runs, days_per_run, split_days) if build_all else [(runs, 1)]
        for job_runs, job_count in pieces:
            n = job_count * count
            key = (sde.type_name(bp), job_runs, format_days(days_per_run * job_runs))
            jobs[key] = jobs.get(key, 0) + n
            for mat_id, per_run in sde.materials.get((bp, act), []):
                if act == MANUFACTURING:
                    per_job = max(job_runs, me_quantity(per_run, me, job_runs))
                else:
                    per_job = per_run * job_runs
                add(demand, mat_id, per_job * n)

    me, te = spec.me, spec.te
    if spec.invented:
        me, te, inv_mats = invention_plan(sde, spec, level)
        for mat_id, qty in inv_mats.items():
            add(demand, mat_id, qty)
    run_job(root_bp, root_act, spec.runs, spec.jobs, me, te)

    def built(type_id):
        if not sde.is_buildable(type_id):
            return False
        return build_all or targets.get(type_id, 0) > 0

    # consumers before producers: reverse DFS postorder from root and targets
    postorder, seen = [], set()

    def visit(type_id):
        seen.add(type_id)
        if type_id == root_prod or built(type_id):
            found = sde.find_blueprint_for_product(type_id)
            if found is not None:
                for mat_id, _ in sde.materials.get(found, []):
                    if built(mat_id) and mat_id not in seen:
                        visit(mat_id)
        postorder.append(type_id)

    for start in [root_prod] + sorted(targets):
        if start not in seen and (start == root_prod or built(start)):
            visit(start)

    produced, to_buy = {}, {}
    for item in reversed(postorder):
        if item == root_prod and targets.get(item, 0) <= 0:
            continue
        deficit = demand.get(item, 0) + targets.get(item, 0) - stocks.get(item, 0)
        if deficit <= 0:
            continue
        bp, act = sde.find_blueprint_for_product(item)
        _, _, out_qty = sde.bp_products[bp]
        runs = math.ceil(deficit / out_qty)
        produced[item] = runs * out_qty
        if is_t1_capital(sde, item):
            run_job(bp, act, runs, 1, 0, 0)
            continue
        invention = None
        if targets.get(item, 0) > 0 and act == MANUFACTURING:
            invention = target_invention(sde, item, runs, level)
        if invention is not None:
            inv_me, inv_te, inv_mats = invention
            for mat_id, qty in inv_mats.items():
                add(demand, mat_id, qty)
            run_job(bp, act, runs, 1, inv_me, inv_te)
        else:
            run_job(bp, act, runs, 1, comp_me, comp_te)

    built_items = set(postorder)
    for item in set(demand) | set(targets):
        if item in built_items:
            continue
        deficit = demand.get(item, 0) + targets.get(item, 0) - stocks.get(item, 0)
        if deficit > 0:
            to_buy[item] = deficit

    materials = []
    for item in set(demand) | set(produced) | set(to_buy):
        if item == root_prod and item not in produced:
            continue
        start = stocks.get(item, 0)
        bought = to_buy.get(item, 0)
        end = start + bought + produced.get(item, 0) - demand.get(item, 0)
        if start == 0 and bought == 0 and end == 0:
            continue
        materials.append((sde.type_name(item), bought, format_buy_volume(bought, item, sde),
                          start, end))
    materials.sort()
    job_rows = [(name, runs, days, count) for (name, runs, days), count in jobs.items()]
    job_rows.sort(key=lambda j: (j[0], j[1], j[3], float(j[2])))
    return materials, job_rows


def cmd_plan(args):
    sde = SDE(args.sde)
    config = load_simple_yaml(args.config)
    try:
        spec = parse_build_string(sde, args.build)
        stocks = parse_stock_file(sde, args.stocks) if args.stocks else {}
        targets = parse_stock_file(sde, args.targets) if args.targets else {}
        materials, jobs = plan(sde, spec, config, build_all=args.build_all,
                               stocks=stocks, targets=targets)
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    os.makedirs(args.output, exist_ok=True)
    with open(os.path.join(args.output, "materials.csv"), "w", newline="",
              encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        writer.writerows(materials)
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="",
              encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["name", "runs", "days", "count"])
        for name, runs, days, count in jobs:
            writer.writerow([name, runs, days, count])
    return 0


def skill_level(value):
    try:
        level = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid skill level: {value!r}")
    if not 1 <= level <= 5:
        raise argparse.ArgumentTypeError("skill level must be between 1 and 5")
    return level


def bounded_int(value, low, high, even=False):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: {value!r}")
    if not low <= number <= high:
        raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
    if even and number % 2:
        raise argparse.ArgumentTypeError("must be an even integer")
    return number


def material_efficiency(value):
    return bounded_int(value, 0, MAX_ME)


def time_efficiency(value):
    return bounded_int(value, 0, 20, even=True)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact typeName of a product or its blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--material-efficiency", "-me", dest="me", type=material_efficiency,
                   default=0, help="Material efficiency 0-10 (default 0)")
    p.add_argument("--time-efficiency", "-te", dest="te", type=time_efficiency,
                   default=0, help="Time efficiency, even 0-20 (default 0)")
    p.add_argument("--display-waste", "-waste", dest="display_waste", action="store_true",
                   help="Show material waste relative to ME 10")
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
    p.add_argument("--build-all", dest="build_all", action="store_true",
                   help="Also build every buildable component, splitting long jobs")
    p.add_argument("--stocks", help="File of '{Item Name} {Quantity}' lines on hand")
    p.add_argument("--targets", help="File of '{Item Name} {Quantity}' stock levels to keep")
    p.set_defaults(func=cmd_plan)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
