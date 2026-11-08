#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
from __future__ import annotations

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
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)


# --------------------------------------------------------------------------
# Loading helpers
# --------------------------------------------------------------------------

def _none(value):
    if value is None:
        return None
    value = value.strip()
    if value == "" or value == "None":
        return None
    return value


def _int(value):
    value = _none(value)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return int(float(value))


def read_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    opener = bz2.open if name.endswith(".bz2") else open
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def read_flat_yaml(path):
    """Parse a flat `key: value` YAML mapping (as used by ship_volumes.yaml)."""
    try:
        import yaml  # type: ignore
    except ImportError:  # pragma: no cover - fallback parser
        yaml = None
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if yaml is not None:
        data = yaml.safe_load(text) or {}
        return {str(k): v for k, v in data.items()}
    result = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip() or ":" not in line:
            continue
        key, _, value = line.rpartition(":")
        key = key.strip().strip("'\"")
        value = value.strip().strip("'\"")
        result[key] = value
    return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = sde_dir

        # Types
        self.types = {}
        self.name_to_ids = {}
        for row in read_csv(sde_dir, "invTypes.csv.bz2"):
            tid = _int(row["typeID"])
            t = {
                "typeID": tid,
                "groupID": _int(row["groupID"]),
                "typeName": row["typeName"],
                "volume": _none(row.get("volume")),
                "published": _int(row.get("published")) == 1,
                "marketGroupID": _int(row.get("marketGroupID")),
            }
            self.types[tid] = t
            if t["published"]:
                self.name_to_ids.setdefault(t["typeName"], []).append(tid)

        self.groups = {}
        for row in read_csv(sde_dir, "invGroups.csv.bz2"):
            self.groups[_int(row["groupID"])] = {
                "categoryID": _int(row["categoryID"]),
                "groupName": row["groupName"],
            }

        self.categories = {}
        for row in read_csv(sde_dir, "invCategories.csv.bz2"):
            self.categories[_int(row["categoryID"])] = row["categoryName"]

        self.market_groups = {}
        for row in read_csv(sde_dir, "invMarketGroups.csv.bz2"):
            self.market_groups[_int(row["marketGroupID"])] = {
                "parent": _int(row.get("parentGroupID")),
                "name": row["marketGroupName"],
            }

        self.meta_groups = {}
        for row in read_csv(sde_dir, "invMetaGroups.csv.bz2"):
            self.meta_groups[_int(row["metaGroupID"])] = row["metaGroupName"]

        self.meta_types = {}
        for row in read_csv(sde_dir, "invMetaTypes.csv.bz2"):
            self.meta_types[_int(row["typeID"])] = _int(row.get("metaGroupID"))

        self.activity_names = {}
        for row in read_csv(sde_dir, "ramActivities.csv.bz2"):
            self.activity_names[_int(row["activityID"])] = row["activityName"]

        # Industry
        self.activity_time = {}
        for row in read_csv(sde_dir, "industryActivity.csv.bz2"):
            key = (_int(row["typeID"]), _int(row["activityID"]))
            self.activity_time[key] = _int(row["time"]) or 0

        # (blueprintID, activityID) -> list of (productID, qty)
        self.products = {}
        # productID -> list of (blueprintID, activityID)
        self.producers = {}
        for row in read_csv(sde_dir, "industryActivityProducts.csv.bz2"):
            bp = _int(row["typeID"])
            act = _int(row["activityID"])
            prod = _int(row["productTypeID"])
            qty = _int(row["quantity"]) or 0
            self.products.setdefault((bp, act), []).append((prod, qty))
            self.producers.setdefault(prod, []).append((bp, act))

        self.materials = {}
        for row in read_csv(sde_dir, "industryActivityMaterials.csv.bz2"):
            key = (_int(row["typeID"]), _int(row["activityID"]))
            self.materials.setdefault(key, []).append(
                (_int(row["materialTypeID"]), _int(row["quantity"]) or 0)
            )

        # (blueprintID, activityID) -> list of skillIDs (invention-type activities only)
        self.skills = {}
        path = os.path.join(sde_dir, "industryActivitySkills.csv.bz2")
        if os.path.exists(path):
            for row in read_csv(sde_dir, "industryActivitySkills.csv.bz2"):
                key = (_int(row["typeID"]), _int(row["activityID"]))
                if key[1] in INVENTION_ACTIVITIES:
                    self.skills.setdefault(key, []).append(_int(row["skillID"]))

        # (blueprintID, activityID, productID) -> probability string
        self.probabilities = {}
        path = os.path.join(sde_dir, "industryActivityProbabilities.csv.bz2")
        if os.path.exists(path):
            for row in read_csv(sde_dir, "industryActivityProbabilities.csv.bz2"):
                key = (_int(row["typeID"]), _int(row["activityID"]),
                       _int(row["productTypeID"]))
                self.probabilities[key] = _none(row.get("probability"))

        vol_path = os.path.join(sde_dir, "ship_volumes.yaml")
        self.ship_volumes = read_flat_yaml(vol_path) if os.path.exists(vol_path) else {}

    # ---------------------------------------------------------------- lookups
    def is_published(self, type_id):
        t = self.types.get(type_id)
        return bool(t and t["published"])

    def build_recipes_for(self, product_id):
        """Return sorted list of (blueprintID, activityID) that build product."""
        out = []
        for bp, act in self.producers.get(product_id, []):
            if act in BUILD_ACTIVITIES and self.is_published(bp):
                out.append((bp, act))
        return sorted(set(out), key=lambda x: (BUILD_ACTIVITIES.index(x[1]), x[0]))

    def is_buildable(self, type_id):
        return bool(self.build_recipes_for(type_id))

    def blueprint_recipe(self, bp_id):
        """Return (activityID, productID, qty) for a blueprint, or None."""
        for act in BUILD_ACTIVITIES:
            prods = self.products.get((bp_id, act))
            if prods:
                prods = sorted(prods, key=lambda p: (not self.is_published(p[0]), p[0]))
                prod, qty = prods[0]
                return act, prod, qty
        return None

    def resolve(self, name):
        """Resolve a product or blueprint name to (blueprintID, activityID, productID, qty)."""
        ids = sorted(self.name_to_ids.get(name, []))
        if not ids:
            raise LookupError(f"Unknown item: {name!r}")
        # Prefer interpreting as a blueprint if it is one.
        for tid in ids:
            rec = self.blueprint_recipe(tid)
            if rec is not None:
                act, prod, qty = rec
                return tid, act, prod, qty
        for tid in ids:
            recipes = self.build_recipes_for(tid)
            if recipes:
                bp, act = recipes[0]
                qty = 0
                for prod, q in self.products.get((bp, act), []):
                    if prod == tid:
                        qty = q
                        break
                return bp, act, tid, qty
        raise LookupError(f"No manufacturing or reaction recipe for: {name!r}")

    def category_and_group(self, type_id):
        group = self.groups.get(self.types[type_id]["groupID"], {})
        category = self.categories.get(group.get("categoryID"), "")
        return category, group.get("groupName", "")

    def market_path(self, type_id):
        mg = self.types[type_id]["marketGroupID"]
        names = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            names.append(self.market_groups[mg]["name"])
            mg = self.market_groups[mg]["parent"]
        if not names:
            return "None"
        return " > ".join(reversed(names))

    def tech_level(self, type_id):
        meta = self.meta_types.get(type_id)
        name = self.meta_groups.get(meta, "") if meta is not None else ""
        if "Tech III" in name:
            return "Tech III"
        if "Tech II" in name:
            return "Tech II"
        return "Tech I"

    def volume(self, type_id):
        category, group = self.category_and_group(type_id)
        if category == "Ship" and group in self.ship_volumes:
            try:
                return "%.2f" % float(self.ship_volumes[group])
            except (TypeError, ValueError):
                pass
        return format_decimal(self.types[type_id]["volume"])


def format_decimal(value):
    if value is None:
        return "0"
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    if d == 0:
        return "0"
    text = format(d.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def render_table(rows, headers=("Item", "Quantity", "Buildable")):
    headers = list(headers)
    widths = [len(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = []
    lines.append("| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)) + " |")
    seps = [":" + "-" * w + ":" for w in widths[:-1]]
    seps.append("-" * (widths[-1] + 1) + ":")
    lines.append("|" + "|".join(seps) + "|")
    for r in rows:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return lines


MAX_ME = 10


def material_amount(per_run, me, runs=1):
    """ceil(max(1, per_run * (1 - ME/100) * runs)) using exact arithmetic."""
    value = Fraction(per_run) * (1 - Fraction(me, 100)) * runs
    return math.ceil(max(Fraction(1), value))


def run_time_minutes(seconds, te):
    return math.ceil(Fraction(seconds) * (1 - Fraction(te, 100)) / 60)


def recipe_report(sde, name, me=0, te=0, display_waste=False):
    bp, act, prod, qty = sde.resolve(name)
    t = sde.types[prod]
    category, group = sde.category_and_group(prod)
    seconds = sde.activity_time.get((bp, act), 0)
    minutes = run_time_minutes(seconds, te)
    effective_me = me if act == MANUFACTURING else 0
    best_me = MAX_ME if act == MANUFACTURING else 0

    mats = []
    for mid, mqty in sde.materials.get((bp, act), []):
        mtype = sde.types.get(mid)
        mname = mtype["typeName"] if mtype else str(mid)
        amount = material_amount(mqty, effective_me)
        waste = amount - material_amount(mqty, best_me)
        mats.append((mname, amount, waste, "Yes" if sde.is_buildable(mid) else "No"))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))
    if display_waste:
        headers = ("Item", "Quantity", "Waste", "Buildable")
        rows = [[n, str(q), str(w), b] for n, q, w, b in mats]
    else:
        headers = ("Item", "Quantity", "Buildable")
        rows = [[n, str(q), b] for n, q, w, b in mats]

    activity = sde.activity_names.get(act) or ("Reactions" if act == REACTIONS else "Manufacturing")

    lines = [
        f"ITEM: {t['typeName']} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {sde.volume(prod)}",
        "",
        "Recipe:",
        f"Activity: {activity}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    lines.extend(render_table(rows, headers))
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Invention / reverse engineering
# --------------------------------------------------------------------------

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

# quality keyword -> (sort rank, base chance, base runs)
RELIC_QUALITIES = [
    ("Intact", 0.26, 20),
    ("Malfunctioning", 0.21, 10),
    ("Wrecked", 0.14, 3),
]

BASE_ME = 2
BASE_TE = 4


def _name_key(name):
    return (name.lower(), name)


def _relic_quality(name):
    for rank, (word, base, runs) in enumerate(RELIC_QUALITIES):
        if name.startswith(word) or (" " + word + " ") in (" " + name + " "):
            return rank, base, runs
    return None


def invention_sources(sde, blueprint_id):
    """Return sorted (sourceBlueprintID, activityID, runs) that invent blueprint_id."""
    out = []
    for src, act in sde.producers.get(blueprint_id, []):
        if act not in INVENTION_ACTIVITIES or not sde.is_published(src):
            continue
        runs = 0
        for prod, qty in sde.products.get((src, act), []):
            if prod == blueprint_id:
                runs = qty
                break
        out.append((src, act, runs))
    return sorted(set(out), key=lambda x: (x[0], x[1]))


def resolve_invention(sde, name):
    """Resolve a product or blueprint name to (productID, blueprintID, sources)."""
    ids = sorted(sde.name_to_ids.get(name, []))
    if not ids:
        raise LookupError(f"Unknown item: {name!r}")
    # Blueprint given directly.
    for tid in ids:
        sources = invention_sources(sde, tid)
        if sources:
            rec = sde.blueprint_recipe(tid)
            if rec is not None:
                return rec[1], tid, sources
    # Product given: find its manufacturing blueprint that can be invented.
    for tid in ids:
        for bp, act in sde.build_recipes_for(tid):
            sources = invention_sources(sde, bp)
            if sources:
                return tid, bp, sources
        for bp, act in sorted(set(sde.producers.get(tid, []))):
            if act in BUILD_ACTIVITIES:
                sources = invention_sources(sde, bp)
                if sources:
                    return tid, bp, sources
    raise LookupError(f"No invention or reverse engineering path for: {name!r}")


def success_chance(base, skill, n_science, decryptor_mult):
    """Float evaluation of the spec formula.

    Each required science skill contributes level/30 (summed term by term),
    the encryption skill contributes level/40. The result is clamped to [0, 1].
    """
    factor = 1.0
    for _ in range(n_science):
        factor += skill / 30
    factor += skill / 40
    p = float(base) * factor * (1 + decryptor_mult / 100)
    return min(max(p, 0.0), 1.0)


def format_percent(p):
    return "%.2f" % (p * 100)


def _render_rows(headers, widths, rows):
    widths = list(widths)
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c) + 1)
    lines = ["|" + "|".join((" " + h).ljust(widths[i]) for i, h in enumerate(headers)) + "|",
             "|" + "|".join("-" * w for w in widths) + "|"]
    for r in rows:
        lines.append("|" + "|".join((" " + c).ljust(widths[i]) for i, c in enumerate(r)) + "|")
    return lines


def invention_report(sde, name, skill):
    product, blueprint, sources = resolve_invention(sde, name)
    t = sde.types[product]
    category, group = sde.category_and_group(product)
    tech = sde.tech_level(product)
    is_t3 = tech == "Tech III" or any(act == REVERSE_ENGINEERING for _, act, _ in sources)
    if is_t3:
        tech = "Tech III"
        relics = [s for s in sources if _relic_quality(sde.types[s[0]]["typeName"])]
        if relics:
            sources = relics
    else:
        tech = "Tech II"

    first_src, first_act, first_runs = sources[0]
    key = (first_src, first_act)

    datacores = sorted({sde.types[m]["typeName"] if m in sde.types else str(m)
                        for m, _ in sde.materials.get(key, [])}, key=_name_key)
    qtys = [q for _, q in sde.materials.get(key, [])]
    per_run = qtys[0] if qtys else 0

    skill_names = sorted({sde.types[s]["typeName"] if s in sde.types else str(s)
                          for s in sde.skills.get(key, [])}, key=_name_key)
    n_science = sum(1 for s in skill_names if "Encryption Methods" not in s)

    minutes = math.ceil(sde.activity_time.get(key, 0) / 60)

    # "None" (no decryptor) comes first, then decryptors by name (as in the spec examples).
    decryptors = [DECRYPTORS[0]] + sorted(DECRYPTORS[1:], key=lambda d: _name_key(d[0]))

    lines = [
        f"ITEM: {t['typeName']} ({product})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {sde.types[first_src]['typeName']} ({first_src})")
    lines += [
        f"Datacores: {', '.join(datacores)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]

    rows = []
    if is_t3:
        relic_rows = []
        for src, act, runs in sources:
            rname = sde.types[src]["typeName"]
            q = _relic_quality(rname)
            if q is None:
                prob = sde.probabilities.get((src, act, blueprint))
                q = (len(RELIC_QUALITIES), float(prob) if prob else 0.0, runs)
            relic_rows.append((q[0], _name_key(rname), rname, q[1], q[2]))
        relic_rows.sort()
        for _, _, rname, base, base_runs in relic_rows:
            for dname, mult, dr, dme, dte in decryptors:
                p = success_chance(base, skill, n_science, mult)
                rows.append([rname, dname, format_percent(p), str(base_runs + dr),
                             str(BASE_ME + dme), str(BASE_TE + dte)])
        lines += _render_rows(
            ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"],
            [30, 33, 13, 6, 4, 4], rows)
    else:
        prob = sde.probabilities.get((first_src, first_act, blueprint))
        base = float(prob) if prob else 0.0
        for dname, mult, dr, dme, dte in decryptors:
            p = success_chance(base, skill, n_science, mult)
            rows.append([dname, format_percent(p), str(first_runs + dr),
                         str(BASE_ME + dme), str(BASE_TE + dte)])
        lines += _render_rows(["Decryptor", "Probability", "Runs", "ME", "TE"],
                              [33, 13, 6, 4, 4], rows)
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Build plans
# --------------------------------------------------------------------------

DECRYPTOR_BY_NAME = {d[0]: d for d in DECRYPTORS}


def _is_int(token):
    try:
        int(token)
        return True
    except ValueError:
        return False


def _parse_build_rest(rest):
    """Parse the tokens after the item name. Returns a spec dict or None."""
    if not rest:
        return {"mode": "normal", "runs": 1, "me": 0, "te": 0}
    if not _is_int(rest[0]):
        return None
    runs = int(rest[0])
    if runs < 1:
        return None
    tail = rest[1:]
    if not tail:
        return {"mode": "normal", "runs": runs, "me": 0, "te": 0}
    if len(tail) == 2 and _is_int(tail[0]) and _is_int(tail[1]):
        return {"mode": "normal", "runs": runs, "me": int(tail[0]), "te": int(tail[1])}
    # Invention / reverse engineering: decryptor name (possibly multi-word), then relic.
    for i in range(len(tail), 0, -1):
        dname = " ".join(tail[:i])
        if dname in DECRYPTOR_BY_NAME:
            relic = " ".join(tail[i:]) or None
            return {"mode": "invention", "runs": runs, "decryptor": dname, "relic": relic}
    return None


def parse_build_string(sde, text):
    tokens = text.split()
    count = 1
    if tokens and len(tokens[-1]) > 1 and tokens[-1][0] in "xX" and _is_int(tokens[-1][1:]):
        count = int(tokens[-1][1:])
        tokens = tokens[:-1]
        if count < 1:
            raise ValueError(f"Invalid number of jobs in build string: {text!r}")
    for i in range(len(tokens), 0, -1):
        name = " ".join(tokens[:i])
        if name not in sde.name_to_ids:
            continue
        spec = _parse_build_rest(tokens[i:])
        if spec is not None:
            spec["name"] = name
            spec["count"] = count
            return spec
    raise ValueError(f"Could not parse build string: {text!r}")


def _yaml_scalar(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    if value in ("", "~", "null", "None"):
        return None
    for conv in (int, float):
        try:
            return conv(value)
        except ValueError:
            pass
    return value


def read_nested_yaml(path):
    """Parse a simple (possibly nested) YAML mapping of scalars."""
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        data = yaml.safe_load(text) or {}
        return data if isinstance(data, dict) else {}
    root = {}
    stack = [(-1, root)]
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip() or ":" not in line:
            continue
        indent = len(line) - len(line.lstrip())
        key, _, value = line.strip().partition(":")
        key = key.strip().strip("'\"")
        while len(stack) > 1 and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1]
        if value.strip() == "":
            child = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _yaml_scalar(value)
    return root


def _cfg_number(data, key, default, conv):
    value = data.get(key) if isinstance(data, dict) else None
    if value is None or value == "":
        return default
    return conv(value)


def read_full_config(path):
    data = read_nested_yaml(path)
    te_bonus = _cfg_number(data, "te_bonus", 0, lambda v: int(float(v)))
    skill = _cfg_number(data, "invention_skill", 5, lambda v: int(float(v))) or 5
    split_days = _cfg_number(data, "split_days", 3.0, lambda v: Fraction(str(v)))
    comp = data.get("component_bpo_defaults") or {}
    comp_me = _cfg_number(comp, "me", 10, lambda v: int(float(v)))
    comp_te = _cfg_number(comp, "te", 20, lambda v: int(float(v)))
    return {
        "te_bonus": te_bonus,
        "invention_skill": skill,
        "split_days": Fraction(split_days),
        "component_me": comp_me,
        "component_te": comp_te,
    }


def read_config(path):
    cfg = read_full_config(path)
    return cfg["te_bonus"], cfg["invention_skill"]


def _invention_plan(sde, spec, skill, blueprint, sources, total_runs, purchases):
    """Add invention inputs to purchases; return (ME, TE) of invented blueprints."""
    dname, mult, druns, dme, dte = DECRYPTOR_BY_NAME[spec["decryptor"]]
    relic = spec.get("relic")
    if relic is not None:
        chosen = [s for s in sources if sde.types[s[0]]["typeName"] == relic]
        if not chosen:
            raise LookupError(f"{relic!r} cannot be used to reverse engineer this item")
        src, act, base_runs = chosen[0]
        quality = _relic_quality(relic)
        if quality is not None:
            base, base_runs = quality[1], quality[2]
        else:
            prob = sde.probabilities.get((src, act, blueprint))
            base = float(prob) if prob else 0.0
    else:
        non_relic = [s for s in sources if not _relic_quality(sde.types[s[0]]["typeName"])]
        src, act, base_runs = (non_relic or sources)[0]
        prob = sde.probabilities.get((src, act, blueprint))
        base = float(prob) if prob else 0.0

    key = (src, act)
    skill_names = {sde.types[s]["typeName"] if s in sde.types else str(s)
                   for s in sde.skills.get(key, [])}
    n_science = sum(1 for s in skill_names if "Encryption Methods" not in s)
    p = success_chance(base, skill, n_science, mult)
    if p <= 0:
        raise LookupError("Invention success chance is zero")

    max_runs = base_runs + druns
    if max_runs < 1:
        raise LookupError("Invented blueprint has no runs")
    blueprints_needed = math.ceil(Fraction(total_runs, max_runs))
    attempts = math.ceil(blueprints_needed / p - 1e-9)

    for mid, qty in sde.materials.get(key, []):
        purchases[mid] = purchases.get(mid, 0) + qty * attempts
    if relic is not None:
        purchases[src] = purchases.get(src, 0) + attempts
    if dname != "None":
        ids = sorted(sde.name_to_ids.get(dname, []))
        if not ids:
            raise LookupError(f"Unknown decryptor: {dname!r}")
        purchases[ids[0]] = purchases.get(ids[0], 0) + attempts
    return BASE_ME + dme, BASE_TE + dte


def _format_float(value):
    return repr(float(value))


def build_plan(sde, spec, te_bonus, skill):
    runs, count = spec["runs"], spec["count"]
    purchases = {}
    if spec["mode"] == "invention":
        product, blueprint, sources = resolve_invention(sde, spec["name"])
        act = None
        for bp, a in sde.build_recipes_for(product):
            if bp == blueprint:
                act = a
        if act is None:
            rec = sde.blueprint_recipe(blueprint)
            act = rec[0] if rec else MANUFACTURING
        me, te = _invention_plan(sde, spec, skill, blueprint, sources, runs * count, purchases)
    else:
        blueprint, act, product, _ = sde.resolve(spec["name"])
        me, te = spec["me"], spec["te"]
    if act != MANUFACTURING:
        me = 0

    for mid, qty in sde.materials.get((blueprint, act), []):
        per_job = math.ceil(max(Fraction(runs), Fraction(qty) * runs * (1 - Fraction(me, 100))))
        purchases[mid] = purchases.get(mid, 0) + per_job * count

    materials = []
    for mid, qty in purchases.items():
        name = sde.types[mid]["typeName"] if mid in sde.types else str(mid)
        vol = Decimal(sde.volume(mid)) if mid in sde.types else Decimal(0)
        materials.append((name, qty, _format_float(vol * qty)))
    materials.sort(key=lambda m: m[0])

    seconds = sde.activity_time.get((blueprint, act), 0)
    days = (Fraction(seconds) * runs * (1 - Fraction(te, 100))
            * (1 - Fraction(te_bonus, 100)) / 86400)
    jobs = [(sde.types[blueprint]["typeName"], runs, _format_float(round(float(days), 2)), count)]
    jobs.sort(key=lambda j: (j[0], j[1], j[3], float(j[2])))
    return materials, jobs


CAPITAL_SHIP_GROUPS = {
    "Capital Industrial Ship", "Carrier", "Dreadnought", "Lancer Dreadnought",
    "Force Auxiliary", "Freighter", "Supercarrier", "Titan",
}


def is_t1_capital(sde, type_id):
    category, group = sde.category_and_group(type_id)
    return (category == "Ship" and group in CAPITAL_SHIP_GROUPS
            and sde.tech_level(type_id) == "Tech I")


def split_runs(total_runs, days_per_run, split_days):
    """Split total_runs into [(runs, count), ...] following the split rules."""
    N = total_runs
    threshold = min(Fraction(30), Fraction(split_days))
    if N <= 1 or days_per_run <= 0 or N * days_per_run < threshold:
        return [(N, 1)]
    # Largest number of runs whose duration stays strictly below the threshold.
    max_runs = max(1, math.ceil(threshold / days_per_run) - 1)
    if N <= max_runs:
        return [(N, 1)]
    t = math.ceil(Fraction(N, max_runs))
    B, x = divmod(N, t)
    if B + 1 == max_runs and x > Fraction(t, 2) and N // (t + 1) + 1 < max_runs:
        t += 1
        B, x = divmod(N, t)
    out = []
    if x:
        out.append((B + 1, x))
    if t - x and B > 0:
        out.append((B, t - x))
    return out


def _job_materials(sde, blueprint, act, me, runs):
    """Materials consumed by a single job of `runs` runs (rounded per job)."""
    out = []
    for mid, qty in sde.materials.get((blueprint, act), []):
        out.append((mid, math.ceil(max(Fraction(runs),
                                       Fraction(qty) * runs * (1 - Fraction(me, 100))))))
    return out


def _days_per_run(sde, blueprint, act, te, te_bonus):
    seconds = sde.activity_time.get((blueprint, act), 0)
    return (Fraction(seconds) * (1 - Fraction(te, 100))
            * (1 - Fraction(te_bonus, 100)) / 86400)


def read_stock_file(sde, path):
    """Parse `{Item Name} {Quantity} ...` lines into {typeID: qty}."""
    out = {}
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            tokens = raw.split()
            if not tokens or tokens[0].startswith("#"):
                continue
            found = None
            for i in range(len(tokens) - 1, 0, -1):
                name = " ".join(tokens[:i])
                if name in sde.name_to_ids and _is_int(tokens[i]):
                    found = (name, int(tokens[i]))
                    break
            if found is None:
                raise ValueError(f"{path}:{lineno}: could not parse line: {raw.strip()!r}")
            name, qty = found
            tid = sorted(sde.name_to_ids[name])[0]
            out[tid] = out.get(tid, 0) + qty
    return out


def build_all_plan(sde, spec, cfg, stocks=None, targets=None, build_all=True):
    stocks = dict(stocks or {})
    targets = dict(targets or {})
    te_bonus = cfg["te_bonus"]
    split_days = cfg["split_days"]
    runs, count = spec["runs"], spec["count"]
    purchases = {}
    demand = {}  # consumption not yet satisfied by building
    if spec["mode"] == "invention":
        product, blueprint, sources = resolve_invention(sde, spec["name"])
        act = None
        for bp, a in sde.build_recipes_for(product):
            if bp == blueprint:
                act = a
        if act is None:
            rec = sde.blueprint_recipe(blueprint)
            act = rec[0] if rec else MANUFACTURING
        me, te = _invention_plan(sde, spec, cfg["invention_skill"], blueprint, sources,
                                 runs * count, demand)
    else:
        blueprint, act, product, _ = sde.resolve(spec["name"])
        me, te = spec["me"], spec["te"]
    if act != MANUFACTURING:
        me = 0

    def splitter(n_runs, dpr):
        if build_all:
            return split_runs(n_runs, dpr, split_days)
        return [(n_runs, 1)]

    jobs = {}  # (name, runs, days) -> count

    def schedule(bp, a, job_me, job_te, job_list):
        name = sde.types[bp]["typeName"]
        dpr = _days_per_run(sde, bp, a, job_te, te_bonus)
        for job_runs, job_count in job_list:
            days = _format_float(round(float(dpr * job_runs), 2))
            key = (name, job_runs, days)
            jobs[key] = jobs.get(key, 0) + job_count
            for mid, amount in _job_materials(sde, bp, a, job_me, job_runs):
                demand[mid] = demand.get(mid, 0) + amount * job_count

    top_dpr = _days_per_run(sde, blueprint, act, te, te_bonus)
    schedule(blueprint, act, me, te,
             [(r, c * count) for r, c in splitter(runs, top_dpr)])

    # Discover the buildable component graph reachable from the top-level recipe
    # (and from stock targets).
    recipes = {}
    edges = {}

    def recipe_for(type_id):
        if type_id in recipes:
            return recipes[type_id]
        rec = None
        found = sde.build_recipes_for(type_id)
        if found:
            bp, a = found[0]
            out_qty = 0
            for prod, q in sde.products.get((bp, a), []):
                if prod == type_id:
                    out_qty = q
                    break
            if out_qty > 0:
                rec = (bp, a, out_qty)
        recipes[type_id] = rec
        return rec

    stack = [mid for mid, _ in sde.materials.get((blueprint, act), [])]
    stack.extend(sorted(targets))
    seen = set()
    while stack:
        tid = stack.pop()
        if tid in seen:
            continue
        seen.add(tid)
        if not build_all and tid not in targets:
            continue
        rec = recipe_for(tid)
        if rec is None:
            continue
        children = [m for m, _ in sde.materials.get((rec[0], rec[1]), [])]
        edges[tid] = children
        if build_all:
            stack.extend(children)

    consumed = {}  # actual consumption by scheduled jobs
    built = {}

    def target_invention(tid, bp, n_runs):
        """Plan invention (no decryptor) for an inventable target; return (ME, TE) or None."""
        if tid not in targets:
            return None
        sources = invention_sources(sde, bp)
        if not sources:
            return None
        ordered = sorted(sources, key=lambda s: (
            _relic_quality(sde.types[s[0]]["typeName"]) is not None,
            (_relic_quality(sde.types[s[0]]["typeName"]) or (0,))[0], s[0]))
        relic = None
        if _relic_quality(sde.types[ordered[0][0]]["typeName"]) is not None:
            relic = sde.types[ordered[0][0]]["typeName"]
        inv_spec = {"decryptor": "None", "relic": relic}
        return _invention_plan(sde, inv_spec, cfg["invention_skill"], bp, sources,
                               n_runs, demand)

    # Topological order (consumers before their inputs); cycles fall back to buying.
    indeg = {tid: 0 for tid in edges}
    for tid, children in edges.items():
        for c in set(children):
            if c in indeg:
                indeg[c] += 1
    ready = sorted(t for t, d in indeg.items() if d == 0)
    while ready:
        tid = ready.pop(0)
        use = demand.pop(tid, 0)
        consumed[tid] = consumed.get(tid, 0) + use
        needed = use + targets.get(tid, 0) - stocks.get(tid, 0)
        bp, a, out_qty = recipes[tid]
        if needed > 0:
            n_runs = math.ceil(Fraction(needed, out_qty))
            built[tid] = n_runs * out_qty
            inv = target_invention(tid, bp, n_runs)
            if inv is not None:
                c_me, c_te = inv
            elif a == REACTIONS or is_t1_capital(sde, tid):
                c_me, c_te = 0, 0
            else:
                c_me, c_te = cfg["component_me"], cfg["component_te"]
            if a != MANUFACTURING:
                c_me = 0
            dpr = _days_per_run(sde, bp, a, c_te, te_bonus)
            schedule(bp, a, c_me, c_te, splitter(n_runs, dpr))
        for c in sorted(set(edges[tid])):
            if c in indeg:
                indeg[c] -= 1
                if indeg[c] == 0:
                    ready.append(c)
        ready.sort()

    # Everything left in demand (plus unmet targets) is bought.
    for tid, amount in demand.items():
        consumed[tid] = consumed.get(tid, 0) + amount
    for tid in set(demand) | set(targets):
        if tid in built or tid in edges and tid not in demand:
            continue
        need = consumed.get(tid, 0) + targets.get(tid, 0) - stocks.get(tid, 0)
        if need > 0:
            purchases[tid] = purchases.get(tid, 0) + need

    materials = []
    for mid in set(purchases) | set(consumed) | set(built):
        to_buy = purchases.get(mid, 0)
        start = stocks.get(mid, 0)
        use = consumed.get(mid, 0)
        made = built.get(mid, 0)
        end = start + to_buy + made - use
        if not (to_buy > 0 or (made > 0 and end > 0) or (start > 0 and use > 0)):
            continue
        name = sde.types[mid]["typeName"] if mid in sde.types else str(mid)
        vol = Decimal(sde.volume(mid)) if mid in sde.types else Decimal(0)
        materials.append((name, to_buy, _format_float(vol * to_buy), start, end))
    materials.sort(key=lambda m: m[0])

    job_rows = [(name, r, days, c) for (name, r, days), c in jobs.items()]
    job_rows.sort(key=lambda j: (j[0], j[1], j[3], float(j[2])))
    return materials, job_rows


def write_plan(output_dir, materials, jobs):
    os.makedirs(output_dir, exist_ok=True)
    with open(os.path.join(output_dir, "materials.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        for row in materials:
            row = list(row) + [0] * (5 - len(row))
            w.writerow(row)
    with open(os.path.join(output_dir, "jobs.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for row in jobs:
            w.writerow(row)


def _skill_level(value):
    try:
        level = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid skill level: {value!r}")
    if not 1 <= level <= 5:
        raise argparse.ArgumentTypeError("skill level must be between 1 and 5")
    return level


def _material_efficiency(value):
    try:
        me = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid material efficiency: {value!r}")
    if not 0 <= me <= 10:
        raise argparse.ArgumentTypeError("material efficiency must be between 0 and 10")
    return me


def _time_efficiency(value):
    try:
        te = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid time efficiency: {value!r}")
    if not 0 <= te <= 20 or te % 2:
        raise argparse.ArgumentTypeError("time efficiency must be an even integer between 0 and 20")
    return te


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command")
    p_recipe = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p_recipe.add_argument("name", help="Exact product or blueprint typeName")
    p_recipe.add_argument("--sde", required=True, help="Path to the SDE directory")
    p_recipe.add_argument("--material-efficiency", "-me", dest="me", type=_material_efficiency,
                          default=0, help="Material efficiency 0-10 (default 0)")
    p_recipe.add_argument("--time-efficiency", "-te", dest="te", type=_time_efficiency,
                          default=0, help="Time efficiency, even 0-20 (default 0)")
    p_recipe.add_argument("--display-waste", "-waste", dest="waste", action="store_true",
                          help="Show material waste compared to ME 10")

    p_inv = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p_inv.add_argument("name", help="Exact product or blueprint typeName")
    p_inv.add_argument("--sde", required=True, help="Path to the SDE directory")
    p_inv.add_argument("--skill", type=_skill_level, default=5,
                       help="Level (1-5) for all relevant skills (default 5)")

    p_plan = sub.add_parser("plan", help="Create a build plan (materials.csv, jobs.csv)")
    p_plan.add_argument("build", help="Build string")
    p_plan.add_argument("--config", required=True, help="YAML build config file")
    p_plan.add_argument("--sde", required=True, help="Path to the SDE directory")
    p_plan.add_argument("--output", required=True, help="Output directory")
    p_plan.add_argument("--build-all", dest="build_all", action="store_true",
                        help="Also build all buildable components, splitting long jobs")
    p_plan.add_argument("--stocks", help="Text file of items on hand: '{Item Name} {Quantity}'")
    p_plan.add_argument("--targets", help="Text file of stock levels to maintain")

    args = parser.parse_args(argv)
    if args.command not in ("recipe", "invention", "plan"):
        parser.print_help()
        return 2

    try:
        sde = SDE(args.sde)
        if args.command == "plan":
            cfg = read_full_config(args.config)
            spec = parse_build_string(sde, args.build)
            stocks = read_stock_file(sde, args.stocks) if args.stocks else {}
            targets = read_stock_file(sde, args.targets) if args.targets else {}
            if args.build_all or stocks or targets:
                materials, jobs = build_all_plan(sde, spec, cfg, stocks, targets,
                                                 build_all=args.build_all)
            else:
                materials, jobs = build_plan(sde, spec, cfg["te_bonus"],
                                             cfg["invention_skill"])
            write_plan(args.output, materials, jobs)
        elif args.command == "recipe":
            print(recipe_report(sde, args.name, args.me, args.te, args.waste))
        else:
            print(invention_report(sde, args.name, args.skill))
    except (LookupError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
