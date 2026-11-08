"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
from __future__ import annotations

import argparse
import bz2
import csv
import math
import sys
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path

MANUFACTURING = 1
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)
TECH_LEVELS = {"Tech I", "Tech II", "Tech III"}
SHIP_CATEGORY = "Ship"


# ---------------------------------------------------------------------------
# Loading helpers
# ---------------------------------------------------------------------------

def read_csv(sde: Path, name: str) -> list[dict]:
    path = sde / name
    if path.exists():
        with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))
    plain = sde / name[:-4] if name.endswith(".bz2") else None
    if plain is not None and plain.exists():
        with open(plain, encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))
    raise FileNotFoundError(f"missing SDE file: {path}")


def to_int(value):
    if value is None:
        return None
    value = value.strip()
    if value in ("", "None"):
        return None
    try:
        return int(value)
    except ValueError:
        return int(Decimal(value))


def to_decimal(value) -> Decimal | None:
    if value is None:
        return None
    value = value.strip()
    if value in ("", "None"):
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def load_simple_yaml(path: Path) -> dict[str, str]:
    """Parse a simple `key: value` YAML mapping (no external dependency).

    One level of nesting is supported: indented keys below a key with an empty
    value are stored as ``parent.child``.
    """
    result: dict[str, str] = {}
    if not path.exists():
        return result
    parent: str | None = None
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip()
            if line.lstrip().startswith("#"):
                continue
            if " #" in line:
                line = line.split(" #", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            indented = line[0] in " \t"
            key, _, value = line.rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            if not key:
                continue
            if indented and parent is not None:
                result[f"{parent}.{key}"] = value
                continue
            if not indented:
                parent = key if value == "" else None
            result[key] = value
    return result


class SDE:
    def __init__(self, path: Path):
        self.path = path
        self.types: dict[int, dict] = {}
        self.names: dict[str, list[int]] = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(row["typeID"])
            self.types[tid] = row
            if to_int(row.get("published")) == 1:
                self.names.setdefault(row["typeName"], []).append(tid)
        self.groups = {to_int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {
            to_int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")
        }
        self.market_groups = {
            to_int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_types = {
            to_int(r["typeID"]): to_int(r["metaGroupID"])
            for r in read_csv(path, "invMetaTypes.csv.bz2")
        }
        self.meta_groups = {
            to_int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(path, "invMetaGroups.csv.bz2")
        }
        self.activity_time: dict[tuple[int, int], int] = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(to_int(r["typeID"]), to_int(r["activityID"]))] = to_int(r["time"])
        # blueprint -> list of (activity, product, qty); product -> list of (blueprint, activity)
        self.bp_products: dict[int, list[tuple[int, int, int]]] = {}
        self.product_bps: dict[int, list[tuple[int, int]]] = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod, qty = to_int(r["typeID"]), to_int(r["productTypeID"]), to_int(r["quantity"])
            self.bp_products.setdefault(bp, []).append((act, prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))
        self.materials: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (to_int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (to_int(r["materialTypeID"]), to_int(r["quantity"]))
            )
        self.ship_volumes = load_simple_yaml(path / "ship_volumes.yaml")
        self._load_invention(path)

    def _load_invention(self, path: Path) -> None:
        # source blueprint -> list of (activity, product blueprint, runs)
        self.inv_products: dict[int, list[tuple[int, int, int]]] = {}
        # product blueprint -> list of (source blueprint, activity, runs)
        self.inv_sources: dict[int, list[tuple[int, int, int]]] = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            src, prod, qty = to_int(r["typeID"]), to_int(r["productTypeID"]), to_int(r["quantity"])
            self.inv_products.setdefault(src, []).append((act, prod, qty))
            self.inv_sources.setdefault(prod, []).append((src, act, qty))
        self.inv_materials: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            self.inv_materials.setdefault((to_int(r["typeID"]), act), []).append(
                (to_int(r["materialTypeID"]), to_int(r["quantity"]))
            )
        self.inv_skills: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for r in read_csv(path, "industryActivitySkills.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            self.inv_skills.setdefault((to_int(r["typeID"]), act), []).append(
                (to_int(r["skillID"]), to_int(r["level"]))
            )
        self.inv_probability: dict[tuple[int, int, int], float] = {}
        for r in read_csv(path, "industryActivityProbabilities.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            prob = to_decimal(r.get("probability"))
            if prob is None:
                continue
            key = (to_int(r["typeID"]), act, to_int(r["productTypeID"]))
            self.inv_probability[key] = float(prob)

    # -- helpers -----------------------------------------------------------
    def is_published(self, tid: int) -> bool:
        row = self.types.get(tid)
        return row is not None and to_int(row.get("published")) == 1

    def name(self, tid: int) -> str:
        row = self.types.get(tid)
        return row["typeName"] if row else str(tid)

    def group_of(self, tid: int) -> dict | None:
        return self.groups.get(to_int(self.types[tid]["groupID"]))

    def category_of(self, tid: int) -> dict | None:
        group = self.group_of(tid)
        return self.categories.get(to_int(group["categoryID"])) if group else None

    def market_path(self, tid: int) -> str:
        mg = to_int(self.types[tid].get("marketGroupID"))
        parts: list[str] = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            parts.append(row["marketGroupName"])
            mg = to_int(row.get("parentGroupID"))
        return " > ".join(reversed(parts)) if parts else "None"

    def tech_level(self, tid: int) -> str:
        name = self.meta_groups.get(self.meta_types.get(tid))
        return name if name in TECH_LEVELS else "Tech I"

    def is_ship(self, tid: int) -> bool:
        cat = self.category_of(tid)
        return cat is not None and cat["categoryName"] == SHIP_CATEGORY

    def volume(self, tid: int) -> str:
        if self.is_ship(tid):
            group = self.group_of(tid)
            packaged = self.ship_volumes.get(group["groupName"]) if group else None
            dec = to_decimal(packaged)
            if dec is not None:
                return f"{dec:.2f}"
        dec = to_decimal(self.types[tid].get("volume")) or Decimal(0)
        return format_decimal(dec)

    def recipes_for_product(self, tid: int) -> list[tuple[int, int]]:
        """Return (blueprint, activity) pairs producing tid, published blueprints first."""
        options = self.product_bps.get(tid, [])
        return sorted(
            options,
            key=lambda o: (
                not self.is_published(o[0]),
                (o[0], o[1]) not in self.activity_time,
                BUILD_ACTIVITIES.index(o[1]),
                o[0],
            ),
        )

    def is_buildable(self, tid: int) -> bool:
        return any(self.is_published(bp) for bp, _ in self.product_bps.get(tid, []))


def format_decimal(dec: Decimal) -> str:
    text = format(dec.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


# ---------------------------------------------------------------------------
# Recipe command
# ---------------------------------------------------------------------------

class RecipeError(Exception):
    pass


def resolve(sde: SDE, name: str) -> tuple[int, int, int]:
    """Resolve a product or blueprint name to (product, blueprint, activity)."""
    candidates = sorted(sde.names.get(name, []))
    if not candidates:
        raise RecipeError(f"Unknown item: {name!r}")
    # Blueprint name?
    for tid in candidates:
        for act, prod, _qty in sorted(sde.bp_products.get(tid, []), key=lambda p: (BUILD_ACTIVITIES.index(p[0]), p[1])):
            return prod, tid, act
    # Product name?
    for tid in candidates:
        options = sde.recipes_for_product(tid)
        if options:
            bp, act = options[0]
            return tid, bp, act
    raise RecipeError(f"No manufacturing or reaction recipe found for {name!r}")


def render_table(rows: list[tuple[str, ...]], header: tuple[str, ...] = ("Item", "Quantity", "Buildable")) -> list[str]:
    n = len(header)
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i]) for i in range(n)]
    def line(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"
    sep = "|" + "|".join(
        ":" + "-" * w + ":" if i < n - 1 else "-" * (w + 1) + ":" for i, w in enumerate(widths)
    ) + "|"
    return [line(header), sep] + [line(r) for r in rows]


MAX_ME = 10


def me_quantity(per_run: int, me: int, runs: int = 1) -> int:
    """max(runs, ceil(per_run * (1 - me/100) * runs)) using exact integer arithmetic."""
    numerator = per_run * (100 - me) * runs
    return max(runs, -(-numerator // 100))


def te_seconds_to_minutes(seconds: int, te: int) -> int:
    """Apply TE at the seconds level, then round up to whole minutes."""
    return -(-(seconds * (100 - te)) // 6000)


def recipe_report(sde: SDE, name: str, me: int = 0, te: int = 0, show_waste: bool = False) -> str:
    product, blueprint, activity = resolve(sde, name)
    qty = next(
        (q for act, prod, q in sde.bp_products.get(blueprint, []) if act == activity and prod == product),
        1,
    )
    seconds = sde.activity_time.get((blueprint, activity), 0) or 0
    minutes = te_seconds_to_minutes(seconds, te)
    group = sde.group_of(product)
    category = sde.category_of(product)
    mats = sde.materials.get((blueprint, activity), [])
    applies_me = activity == MANUFACTURING

    def build_row(m: int, q: int) -> tuple[str, ...]:
        needed = me_quantity(q, me) if applies_me else q
        best = me_quantity(q, MAX_ME) if applies_me else q
        cells = [sde.name(m), str(needed)]
        if show_waste:
            cells.append(str(needed - best))
        cells.append("Yes" if sde.is_buildable(m) else "No")
        return tuple(cells)

    rows = sorted((build_row(m, q) for m, q in mats), key=lambda r: (r[0].lower(), r[0]))
    header = ("Item", "Quantity", "Waste", "Buildable") if show_waste else ("Item", "Quantity", "Buildable")
    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {category['categoryName'] if category else 'None'} > {group['groupName'] if group else 'None'}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {sde.volume(product)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[activity]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    lines.extend(render_table(rows, header))
    return "\n".join(lines)

# ---------------------------------------------------------------------------
# Invention command
# ---------------------------------------------------------------------------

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
RELIC_QUALITIES = ["Intact", "Malfunctioning", "Wrecked"]
RELIC_BASELINES = {
    "Intact": (0.26, 20),
    "Malfunctioning": (0.21, 10),
    "Wrecked": (0.14, 3),
}
BASE_ME = 2
BASE_TE = 4
ENCRYPTION_MARKER = "Encryption Methods"


def ci_key(text: str) -> tuple[str, str]:
    return (text.lower(), text)


def resolve_invention(sde: SDE, name: str) -> tuple[int, int]:
    """Resolve a product or blueprint name to (product, product blueprint) with invention sources."""
    candidates = sorted(sde.names.get(name, []))
    if not candidates:
        raise RecipeError(f"Unknown item: {name!r}")
    options: list[tuple[int, int]] = []
    for tid in candidates:
        # Blueprint name: tid is the invented blueprint
        if tid in sde.inv_sources:
            for act, prod, _q in sorted(sde.bp_products.get(tid, [])):
                if act == MANUFACTURING:
                    options.append((prod, tid))
        # Product name: find its manufacturing blueprint(s) that can be invented
        for bp, act in sde.recipes_for_product(tid):
            if act == MANUFACTURING and bp in sde.inv_sources:
                options.append((tid, bp))
    if not options:
        raise RecipeError(f"No invention or reverse engineering recipe found for {name!r}")
    options.sort(key=lambda o: (not sde.is_published(o[1]), not sde.is_published(o[0]), o[1], o[0]))
    return options[0]


def relic_quality(name: str) -> int:
    first = name.split(" ", 1)[0]
    return RELIC_QUALITIES.index(first) if first in RELIC_QUALITIES else len(RELIC_QUALITIES)


def format_percent(prob: float) -> str:
    return f"{prob * 100:.2f}"


def success_chance(base: float, science_levels: list[int], encryption: int, mult: int) -> float:
    """base * (1 + sum(science)/30 + encryption/40) * (1 + mult/100), clamped to [0, 1].

    Science skills are accumulated one at a time (level/30 each) in float arithmetic,
    which reproduces the reference rounding of the published examples exactly.
    """
    skill_factor = 1.0
    for level in science_levels:
        skill_factor += level / 30
    skill_factor += encryption / 40
    p = base * skill_factor * (1 + mult / 100)
    return min(1.0, max(0.0, p))


def invention_report(sde: SDE, name: str, skill: int) -> str:
    product, product_bp = resolve_invention(sde, name)
    tech = sde.tech_level(product)
    tech3 = tech == "Tech III"
    sources = sorted(
        sde.inv_sources[product_bp],
        key=lambda s: (not sde.is_published(s[0]), relic_quality(sde.name(s[0])) if tech3 else 0,
                       ci_key(sde.name(s[0])), s[0]),
    )
    published = [s for s in sources if sde.is_published(s[0])]
    if published:
        sources = published
    if not tech3:
        sources = sources[:1]
    src, act, _runs = sources[0]

    mats = sde.inv_materials.get((src, act), [])
    datacores = [(m, q) for m, q in mats if sde.name(m).startswith("Datacore")] or mats
    datacore_names = sorted({sde.name(m) for m, _ in datacores}, key=ci_key)
    per_run = max((q for _, q in datacores), default=0)
    skills = sde.inv_skills.get((src, act), [])
    skill_names = sorted({sde.name(s) for s, _ in skills}, key=ci_key)
    science_count = sum(1 for s, _ in skills if ENCRYPTION_MARKER not in sde.name(s))
    science_levels = [skill] * science_count
    encryption_count = 1 if any(ENCRYPTION_MARKER in sde.name(s) for s, _ in skills) else 0
    seconds = sde.activity_time.get((src, act), 0) or 0
    minutes = math.ceil(seconds / 60)

    group = sde.group_of(product)
    category = sde.category_of(product)
    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {category['categoryName'] if category else 'None'} > {group['groupName'] if group else 'None'}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not tech3:
        lines.append(f"Base: {sde.name(src)} ({src})")
    lines += [
        f"Datacores: {', '.join(datacore_names)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]

    rows: list[list[str]] = []
    for s_bp, s_act, s_runs in sources:
        if tech3:
            quality = sde.name(s_bp).split(" ", 1)[0]
            base, base_runs = RELIC_BASELINES.get(
                quality,
                (float(sde.inv_probability.get((s_bp, s_act, product_bp), 0.0)), s_runs),
            )
        else:
            base = float(sde.inv_probability.get((s_bp, s_act, product_bp), 0.0))
            base_runs = s_runs
        for dname, mult, druns, dme, dte in DECRYPTORS:
            chance = success_chance(base, science_levels, encryption_count * skill, mult)
            row = [dname, format_percent(chance), str(base_runs + druns), str(BASE_ME + dme), str(BASE_TE + dte)]
            if tech3:
                row.insert(0, sde.name(s_bp))
            rows.append(row)

    headers = ["Decryptor", "Probability", "Runs", "ME", "TE"]
    widths = [32, 12, 5, 3, 3]
    if tech3:
        headers.insert(0, "Invented From")
        widths.insert(0, 29)

    def line(cells):
        return "|" + "|".join(" " + c.ljust(w) for c, w in zip(cells, widths)) + "|"

    lines.append(line(headers))
    lines.append("|" + "|".join("-" * (w + 1) for w in widths) + "|")
    lines += [line(r) for r in rows]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Plan command
# ---------------------------------------------------------------------------

DECRYPTOR_NAMES = {d[0]: d for d in DECRYPTORS}
SECONDS_PER_DAY = 86400


def is_int(text: str) -> bool:
    return text.isdigit()


def parse_build_string(sde: SDE, build: str) -> dict:
    """Parse a build string into a spec dict.

    Keys: name, runs, count, mode ('normal'|'invention'), me, te, decryptor, relic.
    """
    tokens = build.split()
    count = 1
    if tokens and len(tokens[-1]) > 1 and tokens[-1][0] in "xX" and is_int(tokens[-1][1:]):
        count = int(tokens[-1][1:])
        tokens = tokens[:-1]
    if count < 1:
        raise RecipeError("Number of jobs must be at least 1")
    for i in range(len(tokens), 0, -1):
        name = " ".join(tokens[:i])
        if name not in sde.names:
            continue
        spec = _parse_rest(tokens[i:])
        if spec is not None:
            spec.update(name=name, count=count)
            return spec
    raise RecipeError(f"Could not parse build string: {build!r}")


def _parse_rest(rest: list[str]) -> dict | None:
    if not rest:
        return {"mode": "normal", "runs": 1, "me": 0, "te": 0}
    if not is_int(rest[0]):
        return None
    runs = int(rest[0])
    if runs < 1:
        return None
    tail = rest[1:]
    if not tail:
        return {"mode": "normal", "runs": runs, "me": 0, "te": 0}
    if len(tail) == 2 and all(is_int(t) for t in tail):
        return {"mode": "normal", "runs": runs, "me": int(tail[0]), "te": int(tail[1])}
    for j in range(len(tail), 0, -1):
        dec = " ".join(tail[:j])
        if dec in DECRYPTOR_NAMES:
            relic = " ".join(tail[j:]) or None
            return {"mode": "invention", "runs": runs, "decryptor": dec, "relic": relic}
    return None


def invention_choice(sde: SDE, name: str, relic: str | None, skill: int, decryptor: str):
    """Return (product, product_bp, source, activity, probability, bp_runs, me, te)."""
    product, product_bp = resolve_invention(sde, name)
    sources = sde.inv_sources[product_bp]
    tech3 = sde.tech_level(product) == "Tech III"
    if relic is not None:
        chosen = [s for s in sources if sde.name(s[0]) == relic]
        if not chosen:
            raise RecipeError(f"{relic!r} cannot be used to reverse engineer {name!r}")
    else:
        chosen = sorted(
            sources,
            key=lambda s: (not sde.is_published(s[0]), relic_quality(sde.name(s[0])) if tech3 else 0,
                           ci_key(sde.name(s[0])), s[0]),
        )
    src, act, src_runs = chosen[0]
    if tech3 or relic is not None:
        quality = sde.name(src).split(" ", 1)[0]
        base, base_runs = RELIC_BASELINES.get(
            quality, (float(sde.inv_probability.get((src, act, product_bp), 0.0)), src_runs))
    else:
        base = float(sde.inv_probability.get((src, act, product_bp), 0.0))
        base_runs = src_runs
    skills = sde.inv_skills.get((src, act), [])
    science = [skill] * sum(1 for s, _ in skills if ENCRYPTION_MARKER not in sde.name(s))
    encryption = skill if any(ENCRYPTION_MARKER in sde.name(s) for s, _ in skills) else 0
    _, mult, druns, dme, dte = DECRYPTOR_NAMES[decryptor]
    prob = success_chance(base, science, encryption, mult)
    return product, product_bp, src, act, prob, base_runs + druns, BASE_ME + dme, BASE_TE + dte


def format_volume(qty: int, volume: Decimal) -> str:
    value = float(Decimal(qty) * volume)
    return repr(round(value, 6))


def build_plan(sde: SDE, build: str, te_bonus: int, skill: int,
               build_all: tuple[float, int, int] | None = None,
               stock: dict[int, int] | None = None, targets: dict[int, int] | None = None,
               comp_settings: tuple[float, int, int] = (3, 10, 20)):
    spec = parse_build_string(sde, build)
    runs, count = spec["runs"], spec["count"]
    stock = dict(stock or {})
    targets = dict(targets or {})
    # demand: total quantity required of each item (consumption + stock targets)
    demand: dict[int, int] = {}

    def add(tid: int, qty: int) -> None:
        demand[tid] = demand.get(tid, 0) + qty

    if spec["mode"] == "invention":
        product, blueprint, src, act, prob, bp_runs, me, te = invention_choice(
            sde, spec["name"], spec["relic"], skill, spec["decryptor"])
        if prob <= 0:
            raise RecipeError("Invention success probability is zero")
        blueprints_needed = math.ceil(runs * count / bp_runs)
        attempts = math.ceil(round(blueprints_needed / prob, 9))
        for m, q in sde.inv_materials.get((src, act), []):
            add(m, q * attempts)
        if spec["relic"] is not None:
            add(src, attempts)
        if spec["decryptor"] != "None":
            dec_ids = sorted(sde.names.get(spec["decryptor"], []))
            if dec_ids:
                add(dec_ids[0], attempts)
        activity = MANUFACTURING
    else:
        product, blueprint, activity = resolve(sde, spec["name"])
        me, te = spec["me"], spec["te"]

    # jobs: (blueprint, activity, te, runs) -> count
    jobs: dict[tuple[int, int, int, int], int] = {}

    def add_jobs(bp: int, act: int, job_me: int, job_te: int, job_runs: list[int], target: dict) -> None:
        for r in job_runs:
            key = (bp, act, job_te, r)
            jobs[key] = jobs.get(key, 0) + 1
            for m, q in sde.materials.get((bp, act), []):
                need = me_quantity(q, job_me, r) if act == MANUFACTURING else q * r
                target[m] = target.get(m, 0) + need

    settings = build_all if build_all is not None else comp_settings
    split_days, comp_me, comp_te = settings
    if build_all is None:
        add_jobs(blueprint, activity, me, te, [runs] * count, demand)
    else:
        top_runs: list[int] = []
        for _ in range(count):
            top_runs.extend(split_runs(runs, days_per_run(sde, blueprint, activity, te, te_bonus),
                                       split_days))
        add_jobs(blueprint, activity, me, te, top_runs, demand)

    for tid, qty in targets.items():
        add(tid, qty)
    to_buy, produced = expand_components(
        sde, demand, stock, targets, build_all is not None, add_jobs, te_bonus, split_days,
        comp_me, comp_te, skill)

    material_rows = []
    for tid in demand:
        need = demand.get(tid, 0)
        have = stock.get(tid, 0)
        bought = to_buy.get(tid, 0)
        consumed = need - targets.get(tid, 0)
        end_amount = have + bought + produced.get(tid, 0) - consumed
        if not (bought > 0 or end_amount != have or (have > 0 and consumed > 0)):
            continue
        volume = to_decimal(sde.volume(tid)) or Decimal(0)
        material_rows.append([sde.name(tid), str(bought), format_volume(bought, volume), str(have),
                              str(end_amount)])
    material_rows.sort(key=lambda r: r[0])

    job_rows = []
    for (bp, act, job_te, job_runs), job_count in jobs.items():
        seconds = sde.activity_time.get((bp, act), 0) or 0
        job_seconds = (Decimal(seconds) * (1 - Decimal(job_te) / 100)
                       * (1 - Decimal(te_bonus) / 100) * job_runs)
        days = repr(float(f"{job_seconds / SECONDS_PER_DAY:.2f}"))
        job_rows.append([sde.name(bp), str(job_runs), days, str(job_count)])
    job_rows.sort(key=lambda r: (r[0], int(r[1]), float(r[2]), int(r[3])))
    return material_rows, job_rows


CAPITAL_GROUPS = {
    "Capital Industrial Ship", "Carrier", "Dreadnought", "Lancer Dreadnought", "Force Auxiliary",
    "Freighter", "Jump Freighter", "Supercarrier", "Titan",
}


def is_t1_capital(sde: SDE, tid: int) -> bool:
    if not sde.is_ship(tid) or sde.tech_level(tid) != "Tech I":
        return False
    group = sde.group_of(tid)
    return group is not None and group["groupName"] in CAPITAL_GROUPS


def days_per_run(sde: SDE, bp: int, act: int, te: int, te_bonus: int) -> Fraction:
    """Exact real duration of one run in days."""
    seconds = sde.activity_time.get((bp, act), 0) or 0
    return Fraction(seconds * (100 - te) * (100 - te_bonus), 10000 * SECONDS_PER_DAY)


def split_runs(n: int, per_run: Fraction, split_days: float) -> list[int]:
    """Split n runs into jobs below the day limit, all within 1 run of each other.

    A job reaching the limit counts as breaching it (the spec example splits a
    30-run, exactly 3.0-day reaction job when split_days is 3).
    """
    limit = min(Fraction(30), Fraction(str(split_days)))
    if n <= 1 or per_run <= 0 or per_run * n < limit:
        return [n]
    max_runs = max(1, math.ceil(limit / per_run) - 1)
    t = math.ceil(Fraction(n, max_runs))
    b, x = divmod(n, t)
    if b + 1 == max_runs and 2 * x > t and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = divmod(n, t)
    return [b + 1] * x + [b] * (t - x)


def pick_recipe(sde: SDE, tid: int) -> tuple[int, int] | None:
    for bp, act in sde.recipes_for_product(tid):
        if sde.is_published(bp):
            return bp, act
    return None


def target_invention(sde: SDE, tid: int, skill: int):
    """Invention parameters (no decryptor) for an inventable T2/T3 item, else None."""
    if sde.tech_level(tid) not in ("Tech II", "Tech III"):
        return None
    try:
        choice = invention_choice(sde, sde.name(tid), None, skill, "None")
    except RecipeError:
        return None
    if choice[0] != tid or choice[4] <= 0:
        return None
    return choice


def expand_components(sde: SDE, demand: dict[int, int], stock: dict[int, int],
                      targets: dict[int, int], build_all: bool, add_jobs, te_bonus: int,
                      split_days: float, comp_me: int, comp_te: int, skill: int):
    """Resolve demand into purchases and builds, processing items in topological order.

    Stock is consumed first. With build_all every buildable item is built; otherwise only
    the portion of demand coming from stock targets is built (the rest is bought).
    Returns (to_buy, produced).
    """
    to_buy: dict[int, int] = {}
    produced: dict[int, int] = {}
    recipes: dict[int, tuple[int, int] | None] = {}
    inventions: dict[int, tuple] = {}

    def recipe_of(tid: int):
        if tid not in recipes:
            recipe = None
            if build_all or tid in targets:
                recipe = pick_recipe(sde, tid)
            if recipe is not None and tid in targets:
                inv = target_invention(sde, tid, skill)
                if inv is not None:
                    inventions[tid] = inv
                    recipe = (inv[1], MANUFACTURING)
            recipes[tid] = recipe
        return recipes[tid]

    def children(tid: int) -> list[int]:
        recipe = recipe_of(tid)
        if recipe is None:
            return []
        kids = [m for m, _q in sde.materials.get(recipe, [])]
        if tid in inventions:
            inv = inventions[tid]
            kids += [m for m, _q in sde.inv_materials.get((inv[2], inv[3]), [])]
            if sde.tech_level(tid) == "Tech III":
                kids.append(inv[2])
        return kids

    order: list[int] = []
    state: dict[int, int] = {}

    def visit(tid: int) -> None:
        if state.get(tid) is not None:
            return
        state[tid] = 1
        for m in children(tid):
            if state.get(m) == 1:
                continue  # cycle guard
            visit(m)
        state[tid] = 2
        order.append(tid)

    for tid in sorted(demand):
        visit(tid)
    order.reverse()  # consumers before their materials

    for tid in order:
        need = demand.get(tid, 0)
        net = need - stock.get(tid, 0)
        if net <= 0:
            continue
        recipe = recipes.get(tid)
        build_qty = 0
        if recipe is not None:
            build_qty = net if build_all else min(net, targets.get(tid, 0))
        if net > build_qty:
            to_buy[tid] = to_buy.get(tid, 0) + net - build_qty
        if build_qty <= 0:
            continue
        bp, act = recipe
        out_qty = next((q for a, p, q in sde.bp_products.get(bp, []) if a == act and p == tid), 1) or 1
        total_runs = -(-build_qty // out_qty)
        produced[tid] = produced.get(tid, 0) + total_runs * out_qty
        if tid in inventions:
            _prod, _pbp, src, inv_act, prob, bp_runs, me, te = inventions[tid]
            blueprints_needed = math.ceil(total_runs / bp_runs)
            attempts = math.ceil(round(blueprints_needed / prob, 9))
            for m, q in sde.inv_materials.get((src, inv_act), []):
                demand[m] = demand.get(m, 0) + q * attempts
            if sde.tech_level(tid) == "Tech III":
                demand[src] = demand.get(src, 0) + attempts
            full, rest = divmod(total_runs, bp_runs)
            job_runs = [bp_runs] * full + ([rest] if rest else [])
            add_jobs(bp, MANUFACTURING, me, te, job_runs, demand)
            continue
        me, te = (0, 0) if is_t1_capital(sde, tid) else (comp_me, comp_te)
        if act != MANUFACTURING:
            te = 0  # blueprint TE does not apply to reactions
        job_runs = split_runs(total_runs, days_per_run(sde, bp, act, te, te_bonus), split_days)
        add_jobs(bp, act, me, te, job_runs, demand)
    return to_buy, produced


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def parse_quantity_file(sde: SDE, path: Path) -> dict[int, int]:
    """Parse lines of `{Item Name} {Quantity} [anything...]` into {typeID: quantity}."""
    result: dict[int, int] = {}
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise RecipeError(f"Cannot read {path}: {exc}")
    for lineno, raw in enumerate(text.splitlines(), 1):
        tokens = raw.split()
        if not tokens or tokens[0].startswith("#"):
            continue
        found = None
        for i in range(len(tokens) - 1, 0, -1):
            qty_text = tokens[i].replace(",", "")
            if not is_int(qty_text):
                continue
            name = " ".join(tokens[:i])
            if name in sde.names:
                found = (name, int(qty_text))
                break
        if found is None:
            raise RecipeError(f"{path}:{lineno}: expected '{{Item Name}} {{Quantity}}', got {raw!r}")
        name, qty = found
        tid = sorted(sde.names[name])[0]
        result[tid] = result.get(tid, 0) + qty
    return result


def run_plan(sde: SDE, build: str, config: Path, output: Path, build_all: bool = False,
             stocks: Path | None = None, targets: Path | None = None) -> None:
    cfg = load_simple_yaml(config) if config else {}
    try:
        te_bonus = int(cfg.get("te_bonus", 0) or 0)
        skill = int(cfg.get("invention_skill", 5) or 5)
    except ValueError:
        raise RecipeError("Invalid config values")
    if not 0 <= te_bonus <= 30:
        raise RecipeError("te_bonus must be an integer in [0,30]")
    if not 1 <= skill <= 5:
        raise RecipeError("invention_skill must be an integer in [1,5]")
    stock_map = parse_quantity_file(sde, stocks) if stocks else {}
    target_map = parse_quantity_file(sde, targets) if targets else {}
    comp_settings = (3.0, 10, 20)
    if build_all or target_map:
        try:
            split_days = float(cfg.get("split_days", "") or 3)
            comp_me = int(cfg.get("component_bpo_defaults.me", "") or 10)
            comp_te = int(cfg.get("component_bpo_defaults.te", "") or 20)
        except ValueError:
            raise RecipeError("Invalid config values")
        if not 0 < split_days <= 30 or math.isnan(split_days):
            raise RecipeError("split_days must be a number in (0,30]")
        if not 0 <= comp_me <= 10:
            raise RecipeError("component_bpo_defaults.me must be an integer in [0,10]")
        if not 0 <= comp_te <= 20:
            raise RecipeError("component_bpo_defaults.te must be an integer in [0,20]")
        comp_settings = (split_days, comp_me, comp_te)
    build_settings = comp_settings if build_all else None
    materials, jobs = build_plan(sde, build, te_bonus, skill, build_settings,
                                 stock_map, target_map, comp_settings)
    output.mkdir(parents=True, exist_ok=True)
    write_csv(output / "materials.csv", ["name", "to_buy", "buy_volume", "start_amount", "end_amount"],
              materials)
    write_csv(output / "jobs.csv", ["name", "runs", "days", "count"], jobs)


def me_value(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: {text!r}")
    if not 0 <= value <= 10:
        raise argparse.ArgumentTypeError("must be an integer in [0,10]")
    return value


def te_value(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: {text!r}")
    if not 0 <= value <= 20 or value % 2:
        raise argparse.ArgumentTypeError("must be an even integer in [0,20]")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE Online industry helper")
    sub = parser.add_subparsers(dest="command", required=True)
    rp = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    rp.add_argument("name", help="Exact product or blueprint typeName")
    rp.add_argument("--sde", required=True, help="Path to SDE directory")
    rp.add_argument("--material-efficiency", "-me", dest="me", type=me_value, default=0,
                    help="Material efficiency, integer in [0,10] (default 0)")
    rp.add_argument("--time-efficiency", "-te", dest="te", type=te_value, default=0,
                    help="Time efficiency, even integer in [0,20] (default 0)")
    rp.add_argument("--display-waste", "-waste", dest="waste", action="store_true",
                    help="Show material waste compared to ME 10")
    ip = sub.add_parser("invention", help="Plan invention / reverse engineering")
    ip.add_argument("name", help="Exact product or blueprint typeName")
    ip.add_argument("--sde", required=True, help="Path to SDE directory")
    ip.add_argument("--skill", type=int, default=5, choices=range(1, 6), metavar="{1-5}",
                    help="Level for all relevant skills (default 5)")
    pp = sub.add_parser("plan", help="Create a build plan (materials.csv, jobs.csv)")
    pp.add_argument("build", help="Build string, e.g. 'Barrage L 10 None x10'")
    pp.add_argument("--config", required=True, help="YAML build config file")
    pp.add_argument("--sde", required=True, help="Path to SDE directory")
    pp.add_argument("--output", required=True, help="Output directory")
    pp.add_argument("--build-all", dest="build_all", action="store_true",
                    help="Also build every buildable component in the tree")
    pp.add_argument("--stocks", help="File of '{Item Name} {Quantity}' lines currently on hand")
    pp.add_argument("--targets", help="File of '{Item Name} {Quantity}' stock levels to maintain")
    args = parser.parse_args(argv)

    sde_path = Path(args.sde)
    if not sde_path.is_dir():
        print(f"error: SDE directory not found: {sde_path}", file=sys.stderr)
        return 1
    try:
        sde = SDE(sde_path)
        if args.command == "recipe":
            print(recipe_report(sde, args.name, args.me, args.te, args.waste))
        elif args.command == "plan":
            run_plan(sde, args.build, Path(args.config), Path(args.output), args.build_all,
                     Path(args.stocks) if args.stocks else None,
                     Path(args.targets) if args.targets else None)
        else:
            print(invention_report(sde, args.name, args.skill))
    except (RecipeError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
