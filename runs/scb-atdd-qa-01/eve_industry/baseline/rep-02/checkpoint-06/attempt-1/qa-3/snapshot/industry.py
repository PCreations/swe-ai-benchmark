#!/usr/bin/env python3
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
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
SHIP_CATEGORY_NAME = "Ship"

TECH_LEVEL_BY_META_GROUP = {
    1: "Tech I",
    2: "Tech II",
    14: "Tech III",
    53: "Tech II",  # Structure Tech II
    54: "Tech I",  # Structure Tech I
}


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
    if os.path.exists(path):
        fh = bz2.open(path, "rt", encoding="utf-8", newline="")
    else:
        plain = path[:-4] if path.endswith(".bz2") else path
        if not os.path.exists(plain):
            raise FileNotFoundError(path)
        fh = open(plain, "r", encoding="utf-8", newline="")
    with fh:
        for row in csv.DictReader(fh):
            yield row


def load_simple_yaml_map(path):
    """Parse a flat `key: value` YAML mapping."""
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        pass
    def _scalar(val):
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            return val[1:-1]
        if val in ("null", "~", "None"):
            return None
        try:
            return float(val)
        except ValueError:
            return val

    parent = None
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            indented = line.startswith((" ", "\t"))
            if indented and parent is None:
                continue
            key, _, val = line.rpartition(":")
            key = key.strip().strip("'\"")
            if not indented:
                if not val.strip():
                    parent = key
                    result[key] = {}
                    continue
                parent = None
                result[key] = _scalar(val)
            else:
                if val.strip():
                    result[parent][key] = _scalar(val)
    return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = sde_dir
        self.types = {}
        self.name_to_id = {}
        for r in read_csv(sde_dir, "invTypes.csv.bz2"):
            if _int(r.get("published")) != 1:
                continue
            tid = int(r["typeID"])
            self.types[tid] = {
                "typeID": tid,
                "groupID": _int(r.get("groupID")),
                "typeName": r["typeName"],
                "volume": _none(r.get("volume")),
                "marketGroupID": _int(r.get("marketGroupID")),
            }
            self.name_to_id.setdefault(r["typeName"], tid)

        self.groups = {}
        for r in read_csv(sde_dir, "invGroups.csv.bz2"):
            self.groups[int(r["groupID"])] = {
                "name": r["groupName"],
                "categoryID": _int(r.get("categoryID")),
            }
        self.categories = {}
        for r in read_csv(sde_dir, "invCategories.csv.bz2"):
            self.categories[int(r["categoryID"])] = r["categoryName"]
        self.market_groups = {}
        for r in read_csv(sde_dir, "invMarketGroups.csv.bz2"):
            self.market_groups[int(r["marketGroupID"])] = {
                "name": r["marketGroupName"],
                "parent": _int(r.get("parentGroupID")),
            }
        self.meta_types = {}
        for r in read_csv(sde_dir, "invMetaTypes.csv.bz2"):
            self.meta_types[int(r["typeID"])] = _int(r.get("metaGroupID"))
        self.meta_groups = {}
        for r in read_csv(sde_dir, "invMetaGroups.csv.bz2"):
            self.meta_groups[int(r["metaGroupID"])] = r["metaGroupName"]

        # (blueprintID, activityID) -> time in seconds
        self.activity_time = {}
        for r in read_csv(sde_dir, "industryActivity.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in BUILD_ACTIVITIES:
                self.activity_time[(int(r["typeID"]), act)] = _int(r.get("time")) or 0

        # (blueprintID, activityID) -> (productID, qty); productID -> [(bp, act)]
        self.bp_products = {}
        self.product_sources = {}
        for r in read_csv(sde_dir, "industryActivityProducts.csv.bz2"):
            act = _int(r.get("activityID"))
            if act not in BUILD_ACTIVITIES:
                continue
            bp = int(r["typeID"])
            prod = int(r["productTypeID"])
            qty = _int(r.get("quantity")) or 0
            self.bp_products.setdefault((bp, act), (prod, qty))
            self.product_sources.setdefault(prod, []).append((bp, act))

        self.bp_materials = {}
        for r in read_csv(sde_dir, "industryActivityMaterials.csv.bz2"):
            act = _int(r.get("activityID"))
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.bp_materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), _int(r.get("quantity")) or 0)
            )

        self.ship_volumes = load_simple_yaml_map(
            os.path.join(sde_dir, "ship_volumes.yaml")
        )

    # ---- helpers -------------------------------------------------------
    def _source_rank(self, source):
        bp, act = source
        published = bp in self.types
        return (0 if published else 1, 0 if act == MANUFACTURING else 1, bp)

    def find_recipe(self, product_id):
        sources = self.product_sources.get(product_id, [])
        if not sources:
            return None
        return sorted(sources, key=self._source_rank)[0]

    def is_buildable(self, type_id):
        return any(bp in self.types for bp, _ in self.product_sources.get(type_id, []))

    def category_name(self, type_id):
        g = self.groups.get(self.types[type_id]["groupID"])
        if not g:
            return None
        return self.categories.get(g["categoryID"])

    def group_name(self, type_id):
        g = self.groups.get(self.types[type_id]["groupID"])
        return g["name"] if g else None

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
        mg = self.meta_types.get(type_id)
        if mg in TECH_LEVEL_BY_META_GROUP:
            return TECH_LEVEL_BY_META_GROUP[mg]
        name = self.meta_groups.get(mg)
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, type_id):
        t = self.types[type_id]
        if self.category_name(type_id) == SHIP_CATEGORY_NAME:
            gname = self.group_name(type_id)
            if gname in self.ship_volumes:
                return Decimal(str(self.ship_volumes[gname]))
        try:
            return Decimal(t["volume"]) if t["volume"] is not None else Decimal(0)
        except InvalidOperation:
            return Decimal(0)


def format_volume(value):
    """At least two decimals, more only if significant."""
    s = format(value.normalize() if value != 0 else Decimal(0), "f")
    if "." in s:
        whole, frac = s.split(".", 1)
        frac = frac.rstrip("0")
    else:
        whole, frac = s, ""
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return "{}.{}".format(whole, frac)


def material_amount(qty, me, runs=1):
    """ceil(max(1, qty * (1 - ME/100) * runs)) using exact arithmetic."""
    value = Fraction(qty) * (1 - Fraction(me, 100)) * runs
    return int(math.ceil(max(Fraction(1), value)))


def _validate_efficiency(args):
    me = getattr(args, "material_efficiency", 0)
    te = getattr(args, "time_efficiency", 0)
    if me < 0 or me > 10:
        print("Error: --material-efficiency must be an integer in [0,10]",
              file=sys.stderr)
        return False
    if te < 0 or te > 20 or te % 2 != 0:
        print("Error: --time-efficiency must be an even integer in [0,20]",
              file=sys.stderr)
        return False
    return True


def cmd_recipe(args):
    if not _validate_efficiency(args):
        return 1
    me = args.material_efficiency
    te = args.time_efficiency
    sde = SDE(args.sde)
    name = args.name
    tid = sde.name_to_id.get(name)
    if tid is None:
        print("Error: unknown item '{}'".format(name), file=sys.stderr)
        return 1

    recipe = None
    product_id = tid
    for act in BUILD_ACTIVITIES:
        if (tid, act) in sde.bp_products:
            recipe = (tid, act)
            product_id = sde.bp_products[(tid, act)][0]
            break
    if recipe is None:
        recipe = sde.find_recipe(tid)
    if recipe is None:
        print("Error: no recipe found for '{}'".format(name), file=sys.stderr)
        return 1
    if product_id not in sde.types:
        print("Error: product of '{}' is not published".format(name), file=sys.stderr)
        return 1

    bp, act = recipe
    _, out_qty = sde.bp_products[recipe]
    seconds = sde.activity_time.get(recipe, 0)
    if act != MANUFACTURING:
        me = 0
    seconds = int(math.ceil(Fraction(seconds) * (1 - Fraction(te, 100))))
    minutes = int(math.ceil(Fraction(seconds, 60)))

    mats = []
    for mid, qty in sde.bp_materials.get(recipe, []):
        t = sde.types.get(mid)
        mname = t["typeName"] if t else str(mid)
        needed = material_amount(qty, me)
        waste = needed - material_amount(qty, 10) if act == MANUFACTURING else 0
        mats.append((mname, needed, "Yes" if sde.is_buildable(mid) else "No", waste))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))

    lines = [
        "ITEM: {} ({})".format(sde.types[product_id]["typeName"], product_id),
        "Group: {} > {}".format(
            sde.category_name(product_id), sde.group_name(product_id)
        ),
        "Market Group: {}".format(sde.market_path(product_id)),
        "Tech Level: {}".format(sde.tech_level(product_id)),
        "Volume: {}".format(format_volume(sde.volume(product_id))),
        "",
        "Recipe:",
        "Activity: {}".format(ACTIVITY_NAMES[act]),
        "Output Quantity: {}".format(out_qty),
        "Run Time: {}".format(minutes),
    ]
    if args.display_waste:
        lines += ["| Item | Quantity | Waste | Buildable |", "|:-:|:---:|:---:|---:|"]
    else:
        lines += ["| Item | Quantity | Buildable |", "|:-:|:---:|---:|"]
    for mname, qty, buildable, waste in mats:
        if args.display_waste:
            lines.append("| {} | {} | {} | {} |".format(mname, qty, waste, buildable))
        else:
            lines.append("| {} | {} | {} |".format(mname, qty, buildable))
    print("\n".join(lines))
    return 0


# ---------------------------------------------------------------------------
# Invention / reverse engineering
# ---------------------------------------------------------------------------
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)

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
RELIC_BASELINES = [
    # quality prefix, base chance, base runs
    ("Intact", 0.26, 20),
    ("Malfunctioning", 0.21, 10),
    ("Wrecked", 0.14, 3),
]
BASE_ME = 2
BASE_TE = 4


def _relic_quality(name):
    words = name.split()
    for idx, (prefix, chance, runs) in enumerate(RELIC_BASELINES):
        if prefix in words:
            return idx, chance, runs
    return None


class InventionData:
    def __init__(self, sde):
        d = sde.dir
        self.time = {}
        for r in read_csv(d, "industryActivity.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in INVENTION_ACTIVITIES:
                self.time[(int(r["typeID"]), act)] = _int(r.get("time")) or 0
        # target blueprint -> [(source, act, qty)]
        self.sources = {}
        for r in read_csv(d, "industryActivityProducts.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in INVENTION_ACTIVITIES:
                self.sources.setdefault(int(r["productTypeID"]), []).append(
                    (int(r["typeID"]), act, _int(r.get("quantity")) or 0)
                )
        self.prob = {}
        for r in read_csv(d, "industryActivityProbabilities.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in INVENTION_ACTIVITIES:
                try:
                    pr = float(r.get("probability"))
                except (TypeError, ValueError):
                    continue
                self.prob[(int(r["typeID"]), act, int(r["productTypeID"]))] = pr
        self.materials = {}
        for r in read_csv(d, "industryActivityMaterials.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in INVENTION_ACTIVITIES:
                self.materials.setdefault((int(r["typeID"]), act), []).append(
                    (int(r["materialTypeID"]), _int(r.get("quantity")) or 0)
                )
        self.skills = {}
        for r in read_csv(d, "industryActivitySkills.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in INVENTION_ACTIVITIES:
                self.skills.setdefault((int(r["typeID"]), act), []).append(
                    int(r["skillID"])
                )


def _type_name(sde, tid):
    t = sde.types.get(tid)
    return t["typeName"] if t else str(tid)


def _is_encryption_skill(name):
    return "encryption methods" in name.lower()


def _chance(base, science_levels, encryption_levels, multiplier):
    factor = 1.0
    for lvl in science_levels:
        factor += lvl / 30
    for lvl in encryption_levels:
        factor += lvl / 40
    p = base * factor * (1 + multiplier / 100)
    return min(1.0, max(0.0, p))


def _fmt_pct(p):
    return "{:.2f}".format(p * 100)


def cmd_invention(args):
    if args.skill < 1 or args.skill > 5:
        print("Error: --skill must be between 1 and 5", file=sys.stderr)
        return 1
    sde = SDE(args.sde)
    inv = InventionData(sde)
    tid = sde.name_to_id.get(args.name)
    if tid is None:
        print("Error: unknown item '{}'".format(args.name), file=sys.stderr)
        return 1

    # Resolve to product and the (invented) blueprint that builds it.
    product_id = tid
    target_bp = None
    for act in BUILD_ACTIVITIES:
        if (tid, act) in sde.bp_products:
            product_id = sde.bp_products[(tid, act)][0]
            target_bp = tid
            break
    if target_bp is None or target_bp not in inv.sources:
        candidates = [
            bp for bp, _ in sorted(
                sde.product_sources.get(product_id, []), key=sde._source_rank
            )
        ]
        invented = [bp for bp in candidates if bp in inv.sources]
        if invented:
            target_bp = invented[0]
        elif target_bp is None and candidates:
            target_bp = candidates[0]
    if product_id not in sde.types:
        print("Error: product of '{}' is not published".format(args.name),
              file=sys.stderr)
        return 1
    sources = inv.sources.get(target_bp, []) if target_bp is not None else []
    if not sources:
        print("Error: '{}' cannot be invented".format(args.name), file=sys.stderr)
        return 1

    # Prefer published sources.
    pub = [s for s in sources if s[0] in sde.types]
    if pub:
        sources = pub
    tech = sde.tech_level(product_id)
    relic_sources = [s for s in sources if _relic_quality(_type_name(sde, s[0]))]
    is_t3 = tech == "Tech III" or (
        tech != "Tech II" and relic_sources and len(relic_sources) == len(sources)
    )
    if is_t3:
        tech = "Tech III"
        if relic_sources:
            sources = relic_sources
    elif tech != "Tech II":
        tech = "Tech II"

    def src_key(s):
        name = _type_name(sde, s[0])
        q = _relic_quality(name) if is_t3 else None
        return (q[0] if q else 99, 0 if s[1] == INVENTION else 1,
                name.lower(), s[0])

    sources = sorted(sources, key=src_key)
    primary_bp, primary_act, _ = sources[0]
    key = (primary_bp, primary_act)

    mats = inv.materials.get(key, [])
    datacores = sorted({_type_name(sde, m) for m, _ in mats},
                       key=lambda n: (n.lower(), n))
    qtys = [q for _, q in mats]
    per_run = qtys[0] if qtys else 0
    skill_ids = inv.skills.get(key, [])
    skill_names = sorted({_type_name(sde, s) for s in skill_ids},
                         key=lambda n: (n.lower(), n))
    seconds = inv.time.get(key, 0)
    minutes = int(math.ceil(seconds / 60.0))

    def chance_for(src_key_, base):
        names = [_type_name(sde, s) for s in inv.skills.get(src_key_, [])]
        sci = [args.skill for n in names if not _is_encryption_skill(n)]
        enc = [args.skill for n in names if _is_encryption_skill(n)]
        return lambda mult: _chance(base, sci, enc, mult)

    lines = [
        "ITEM: {} ({})".format(sde.types[product_id]["typeName"], product_id),
        "Group: {} > {}".format(
            sde.category_name(product_id), sde.group_name(product_id)
        ),
        "Market Group: {}".format(sde.market_path(product_id)),
        "Tech Level: {}".format(tech),
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append("Base: {} ({})".format(_type_name(sde, primary_bp), primary_bp))
    lines += [
        "Datacores: {}".format(", ".join(datacores)),
        "Required Per Run: {}".format(per_run),
        "Skills: {}".format(", ".join(skill_names)),
        "Time: {}".format(minutes),
        "Probabilities:",
    ]
    dec_order = [DECRYPTORS[0]] + sorted(DECRYPTORS[1:], key=lambda d: d[0].lower())

    def row_cells(dec, fn, base_runs):
        name, mult, druns, dme, dte = dec
        return [
            (" " + name).ljust(33),
            (" " + _fmt_pct(fn(mult))).ljust(13),
            (" " + str(base_runs + druns)).ljust(6),
            (" " + str(BASE_ME + dme)).ljust(4),
            (" " + str(BASE_TE + dte)).ljust(4),
        ]

    if is_t3:
        lines.append("| Invented From                | Decryptor                       "
                     "| Probability | Runs | ME | TE |")
        lines.append("|------------------------------|---------------------------------"
                     "|-------------|------|----|----|")
        for bp, act, qty in sources:
            rname = _type_name(sde, bp)
            q = _relic_quality(rname)
            base = q[1] if q else inv.prob.get((bp, act, target_bp), 0.0)
            base_runs = q[2] if q else qty
            fn = chance_for((bp, act), base)
            for dec in dec_order:
                cells = [(" " + rname).ljust(30)] + row_cells(dec, fn, base_runs)
                lines.append(_join_row(cells))
    else:
        lines.append("| Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|---------------------------------|-------------|------|----|----|")
        _, _, qty = sources[0]
        base = inv.prob.get((primary_bp, primary_act, target_bp), 0.0)
        fn = chance_for(key, base)
        for dec in dec_order:
            lines.append(_join_row(row_cells(dec, fn, qty)))
    print("\n".join(lines))
    return 0


def _join_row(cells):
    """Cells already include padding to the width of their dash ruler."""
    return "|" + "|".join(cells) + "|"


# ---------------------------------------------------------------------------
# Build plans
# ---------------------------------------------------------------------------
class PlanError(Exception):
    pass


def _manufacturing_recipe(sde, product_id):
    """Return the (blueprint, activity) building `product_id`."""
    return sde.find_recipe(product_id)


def _decryptor_lookup(name):
    low = name.strip().lower()
    for dec in DECRYPTORS:
        dname = dec[0].lower()
        if low == dname or (dname.endswith(" decryptor") and low == dname[:-10]):
            return dec
    return None


def _invention_sources(sde, inv, product_id):
    """Return (target_bp, [(src, act, qty)]) for an invented product."""
    candidates = [bp for bp, _ in sorted(
        sde.product_sources.get(product_id, []), key=sde._source_rank)]
    for bp in candidates:
        if bp in inv.sources:
            sources = inv.sources[bp]
            pub = [s for s in sources if s[0] in sde.types]
            return bp, (pub or sources)
    return None, []


def _parse_jobs_suffix(tokens):
    if tokens and len(tokens[-1]) > 1 and tokens[-1][0] in "xX" \
            and tokens[-1][1:].isdigit():
        return tokens[:-1], int(tokens[-1][1:])
    return tokens, 1


def _is_int(tok):
    return tok.lstrip("+-").isdigit()


def parse_build_string(sde, inv, text):
    tokens = text.split()
    tokens, jobs = _parse_jobs_suffix(tokens)
    if not tokens:
        raise PlanError("empty build string")
    names = sde.name_to_id

    # Normal: name runs me te
    if len(tokens) >= 4 and all(_is_int(t) for t in tokens[-3:]):
        name = " ".join(tokens[:-3])
        if name in names:
            return {"kind": "normal", "name": name, "runs": int(tokens[-3]),
                    "me": int(tokens[-2]), "te": int(tokens[-1]), "jobs": jobs}

    # Invention / reverse engineering: find a runs token followed by a
    # decryptor (or None) and optionally a relic name.
    for i in range(len(tokens) - 2, 0, -1):
        if not _is_int(tokens[i]):
            continue
        name = " ".join(tokens[:i])
        if name not in names:
            continue
        rest = tokens[i + 1:]
        for j in range(1, len(rest) + 1):
            dec = _decryptor_lookup(" ".join(rest[:j]))
            if dec is None:
                continue
            relic = " ".join(rest[j:])
            if relic:
                if relic not in names or not _relic_quality(relic):
                    continue
                return {"kind": "reverse", "name": name, "runs": int(tokens[i]),
                        "decryptor": dec, "relic": relic, "jobs": jobs}
            return {"kind": "invention", "name": name, "runs": int(tokens[i]),
                    "decryptor": dec, "jobs": jobs}

    # Item: name [runs]
    if len(tokens) >= 2 and _is_int(tokens[-1]):
        name = " ".join(tokens[:-1])
        if name in names:
            return {"kind": "item", "name": name, "runs": int(tokens[-1]),
                    "me": 0, "te": 0, "jobs": jobs}
    name = " ".join(tokens)
    if name in names:
        return {"kind": "item", "name": name, "runs": 1, "me": 0, "te": 0,
                "jobs": jobs}
    raise PlanError("could not parse build string '{}'".format(text))


def _resolve_product(sde, name):
    tid = sde.name_to_id[name]
    for act in BUILD_ACTIVITIES:
        if (tid, act) in sde.bp_products:
            return sde.bp_products[(tid, act)][0]
    return tid


def _fmt_float(value, digits=2):
    return repr(round(float(value), digits))


def cmd_plan(args):
    config = load_simple_yaml_map(args.config) if args.config else {}
    te_bonus = Fraction(str(config.get("te_bonus", 0) or 0))
    skill = int(float(config.get("invention_skill", 5) or 5))
    if te_bonus < 0 or te_bonus > 30:
        print("Error: te_bonus must be in [0,30]", file=sys.stderr)
        return 1
    if skill < 1 or skill > 5:
        print("Error: invention_skill must be between 1 and 5", file=sys.stderr)
        return 1
    try:
        raw_split = config.get("split_days", 3)
        split_days = Fraction(str(3 if raw_split is None else raw_split))
    except (ValueError, ZeroDivisionError):
        print("Error: split_days must be a number", file=sys.stderr)
        return 1
    if split_days <= 0 or split_days > 30:
        print("Error: split_days must be in (0,30]", file=sys.stderr)
        return 1
    comp = config.get("component_bpo_defaults") or {}
    if not isinstance(comp, dict):
        comp = {}
    try:
        comp_me = int(float(10 if comp.get("me") is None else comp.get("me")))
        comp_te = int(float(20 if comp.get("te") is None else comp.get("te")))
    except (TypeError, ValueError):
        print("Error: invalid component_bpo_defaults", file=sys.stderr)
        return 1
    if comp_me < 0 or comp_me > 10:
        print("Error: component_bpo_defaults.me must be in [0,10]", file=sys.stderr)
        return 1
    if comp_te < 0 or comp_te > 20:
        print("Error: component_bpo_defaults.te must be in [0,20]", file=sys.stderr)
        return 1
    sde = SDE(args.sde)
    inv = InventionData(sde)
    try:
        spec = parse_build_string(sde, inv, args.build)
    except PlanError as exc:
        print("Error: {}".format(exc), file=sys.stderr)
        return 1

    product_id = _resolve_product(sde, spec["name"])
    runs, jobs = spec["runs"], spec["jobs"]
    if runs < 1 or jobs < 1:
        print("Error: runs and jobs must be positive", file=sys.stderr)
        return 1
    to_buy = {}

    def add(tid, qty):
        if qty > 0:
            to_buy[tid] = to_buy.get(tid, 0) + qty

    if spec["kind"] in ("invention", "reverse"):
        target_bp, sources = _invention_sources(sde, inv, product_id)
        if not sources:
            print("Error: '{}' cannot be invented".format(spec["name"]),
                  file=sys.stderr)
            return 1
        dname, mult, druns, dme, dte = spec["decryptor"]
        if spec["kind"] == "reverse":
            relic_id = sde.name_to_id[spec["relic"]]
            match = [s for s in sources if s[0] == relic_id]
            if not match:
                print("Error: '{}' cannot be reverse engineered from '{}'".format(
                    spec["name"], spec["relic"]), file=sys.stderr)
                return 1
            src, act, qty = match[0]
            _, base, base_runs = _relic_quality(spec["relic"])
        else:
            def _src_key(s):
                rq = _relic_quality(_type_name(sde, s[0]))
                return (rq[0] if rq else -1, 0 if s[1] == INVENTION else 1,
                        _type_name(sde, s[0]).lower(), s[0])
            src, act, qty = sorted(sources, key=_src_key)[0]
            q = _relic_quality(_type_name(sde, src))
            if q:
                base, base_runs = q[1], q[2]
            else:
                base = inv.prob.get((src, act, target_bp), 0.0)
                base_runs = qty
        snames = [_type_name(sde, s) for s in inv.skills.get((src, act), [])]
        sci = [skill for n in snames if not _is_encryption_skill(n)]
        enc = [skill for n in snames if _is_encryption_skill(n)]
        chance = _chance(base, sci, enc, mult)
        if chance <= 0:
            print("Error: invention chance is zero", file=sys.stderr)
            return 1
        bp_runs = max(1, base_runs + druns)
        me, te = BASE_ME + dme, BASE_TE + dte
        successes = -(-(runs * jobs) // bp_runs)
        attempts = int(math.ceil(round(successes / chance, 9)))
        for mid, mqty in inv.materials.get((src, act), []):
            add(mid, mqty * attempts)
        if dname != "None":
            did = sde.name_to_id.get(dname)
            if did is not None:
                add(did, attempts)
        if src in sde.types and _relic_quality(_type_name(sde, src)):
            add(src, attempts)
    else:
        me, te = spec["me"], spec["te"]
        if me < 0 or me > 10:
            print("Error: ME must be an integer in [0,10]", file=sys.stderr)
            return 1
        if te < 0 or te > 20 or te % 2 != 0:
            print("Error: TE must be an even integer in [0,20]", file=sys.stderr)
            return 1

    recipe = _manufacturing_recipe(sde, product_id)
    if recipe is None:
        print("Error: no recipe found for '{}'".format(spec["name"]),
              file=sys.stderr)
        return 1

    stocks, targets = {}, {}
    try:
        if getattr(args, "stocks", None):
            stocks = parse_stock_file(sde, args.stocks)
        if getattr(args, "targets", None):
            targets = parse_stock_file(sde, args.targets)
    except OSError as exc:
        print("Error: {}".format(exc), file=sys.stderr)
        return 1

    planner = _Planner(sde, te_bonus, split_days)
    for mid, qty in to_buy.items():
        planner.add_demand(mid, qty)
    planner.schedule(recipe, runs, jobs, me, te)
    inv_cache = {}

    def inventor(tid):
        if tid not in inv_cache:
            inv_cache[tid] = _invention_params(sde, inv, tid, skill)
        return inv_cache[tid]

    planner.build(product_id, comp_me, comp_te,
                  build_all=getattr(args, "build_all", False),
                  stocks=stocks, targets=targets, inventor=inventor)

    os.makedirs(args.output, exist_ok=True)
    rows = []
    involved = set(planner.demand) | set(planner.produced)
    for tid in targets:
        if targets[tid] > stocks.get(tid, 0):
            involved.add(tid)
    for tid in involved:
        need = planner.demand.get(tid, 0)
        start = stocks.get(tid, 0)
        made = planner.produced.get(tid, 0)
        buy = 0
        if tid not in planner.produced:
            buy = max(0, need + targets.get(tid, 0) - start)
        end = start + made + buy - need
        if buy <= 0 and end <= 0 and start <= 0:
            continue
        name = _type_name(sde, tid)
        vol = sde.volume(tid) * buy if tid in sde.types else Decimal(0)
        rows.append((name, buy, _fmt_float(vol), start, end))
    rows.sort(key=lambda r: r[0])
    with open(os.path.join(args.output, "materials.csv"), "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        w.writerows(rows)

    job_rows = []
    for (bp_id, r), (d, c) in planner.jobs.items():
        job_rows.append((_type_name(sde, bp_id), r, d, c))
    job_rows.sort(key=lambda row: (row[0], row[1], row[3], row[2]))
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for name, r, d, c in job_rows:
            w.writerow([name, r, _fmt_float(d), c])
    return 0


CAPITAL_GROUPS = {
    "Carrier", "Dreadnought", "Lancer Dreadnought", "Freighter", "Supercarrier",
    "Titan", "Capital Industrial Ship", "Force Auxiliary", "Jump Freighter",
}


def _is_t1_capital(sde, tid):
    if tid not in sde.types or sde.category_name(tid) != SHIP_CATEGORY_NAME:
        return False
    if sde.tech_level(tid) != "Tech I":
        return False
    path = sde.market_path(tid)
    if path != "None":
        return "Capital Ships" in path.split(" > ")
    return sde.group_name(tid) in CAPITAL_GROUPS


def split_job(n, days_per_run, split_days):
    """Split `n` runs into [(runs, count)] respecting the day threshold.

    A job whose duration exceeds the threshold is split into the fewest
    pieces (each lasting at most the threshold) with balanced runs.
    """
    limit = min(Fraction(30), split_days)
    if n <= 1 or days_per_run <= 0 or n * days_per_run <= limit:
        return [(n, 1)]
    max_runs = max(1, int(limit // days_per_run))
    t = max(2, -(-n // max_runs))
    b, x = n // t, n % t
    out = []
    if x:
        out.append((b + 1, x))
    if t - x:
        out.append((b, t - x))
    return out


class _Planner:
    def __init__(self, sde, te_bonus, split_days):
        self.sde = sde
        self.te_bonus = te_bonus
        self.split_days = split_days
        self.demand = {}
        self.produced = {}
        self.jobs = {}  # (bp, runs) -> [days, count]

    def add_demand(self, tid, qty):
        if qty > 0:
            self.demand[tid] = self.demand.get(tid, 0) + qty

    def days_per_run(self, recipe, te):
        bp, act = recipe
        if act != MANUFACTURING:
            te = 0
        return Fraction(self.sde.activity_time.get(recipe, 0)) \
            * (1 - Fraction(te, 100)) * (1 - self.te_bonus / 100) / 86400

    def schedule(self, recipe, runs, count, me, te):
        """Schedule `count` jobs of `runs` runs each (splitting as needed)."""
        bp, act = recipe
        mat_me = me if act == MANUFACTURING else 0
        dpr = self.days_per_run(recipe, te)
        for piece_runs, piece_count in split_job(runs, dpr, self.split_days):
            total = piece_count * count
            for mid, mqty in self.sde.bp_materials.get(recipe, []):
                per_job = max(piece_runs, int(math.ceil(
                    Fraction(mqty) * piece_runs * (1 - Fraction(mat_me, 100)))))
                self.add_demand(mid, per_job * total)
            key = (bp, piece_runs)
            if key in self.jobs:
                self.jobs[key][1] += total
            else:
                self.jobs[key] = [dpr * piece_runs, total]

    def _component_recipe(self, tid):
        if not self.sde.is_buildable(tid):
            return None
        recipe = self.sde.find_recipe(tid)
        if recipe is None or recipe not in self.sde.bp_products:
            return None
        if self.sde.bp_products[recipe][1] <= 0:
            return None
        return recipe

    def build(self, root, comp_me, comp_te, build_all=False, stocks=None,
              targets=None, inventor=None):
        """Build components / stock targets in topological order.

        `stocks` maps typeID -> quantity on hand, `targets` maps typeID ->
        desired end stock level, `inventor(tid)` returns invention
        parameters for inventable items (or None).
        """
        stocks = stocks or {}
        targets = targets or {}
        order = []
        state = {}
        sys.setrecursionlimit(max(10000, sys.getrecursionlimit()))

        def visit(tid):
            if state.get(tid):
                return
            state[tid] = 1
            recipe = self._component_recipe(tid) if tid != root \
                else self.sde.find_recipe(tid)
            if recipe is not None:
                for mid, _ in self.sde.bp_materials.get(recipe, []):
                    if mid != root and self._component_recipe(mid) is not None:
                        visit(mid)
            order.append(tid)

        if root is not None:
            visit(root)
        for tid in sorted(targets):
            if tid != root and self._component_recipe(tid) is not None:
                visit(tid)
        order.reverse()
        for tid in order:
            if tid == root:
                # The explicitly requested runs are the plan's output; a stock
                # target on the root item requires building extra on top.
                if tid not in targets:
                    continue
                need = targets[tid] - stocks.get(tid, 0) \
                    - self.produced.get(tid, 0)
            else:
                if not build_all and tid not in targets:
                    continue
                need = self.demand.get(tid, 0) + targets.get(tid, 0) \
                    - stocks.get(tid, 0) - self.produced.get(tid, 0)
            if need <= 0:
                continue
            recipe = self._component_recipe(tid)
            if recipe is None:
                continue
            out_qty = self.sde.bp_products[recipe][1]
            runs = -(-need // out_qty)
            self.produced[tid] = self.produced.get(tid, 0) + runs * out_qty
            params = inventor(tid) if (inventor and tid in targets) else None
            if params is not None:
                bp_runs, chance, me, te, mats = params
                successes = -(-runs // bp_runs)
                attempts = int(math.ceil(round(successes / chance, 9)))
                for mid, mqty in mats:
                    self.add_demand(mid, mqty * attempts)
                full, rem = divmod(runs, bp_runs)
                if full:
                    self.schedule(recipe, bp_runs, full, me, te)
                if rem:
                    self.schedule(recipe, rem, 1, me, te)
                continue
            if _is_t1_capital(self.sde, tid):
                me, te = 0, 0
            else:
                me, te = comp_me, comp_te
            self.schedule(recipe, runs, 1, me, te)

    def build_all(self, root, comp_me, comp_te):
        self.build(root, comp_me, comp_te, build_all=True)


def _invention_params(sde, inv, product_id, skill):
    """No-decryptor invention parameters: (bp_runs, chance, me, te, mats)."""
    target_bp, sources = _invention_sources(sde, inv, product_id)
    if not sources:
        return None

    def _src_key(s):
        rq = _relic_quality(_type_name(sde, s[0]))
        return (rq[0] if rq else -1, 0 if s[1] == INVENTION else 1,
                _type_name(sde, s[0]).lower(), s[0])

    src, act, qty = sorted(sources, key=_src_key)[0]
    q = _relic_quality(_type_name(sde, src))
    if q:
        base, base_runs = q[1], q[2]
    else:
        base = inv.prob.get((src, act, target_bp), 0.0)
        base_runs = qty
    snames = [_type_name(sde, s) for s in inv.skills.get((src, act), [])]
    sci = [skill for n in snames if not _is_encryption_skill(n)]
    enc = [skill for n in snames if _is_encryption_skill(n)]
    chance = _chance(base, sci, enc, 0)
    if chance <= 0:
        return None
    mats = list(inv.materials.get((src, act), []))
    if src in sde.types and q:
        mats.append((src, 1))
    return max(1, base_runs), chance, BASE_ME, BASE_TE, mats


_SPACE_CHARS = "\u00a0\u202f\u2009\u2007\u2008\u200a\u3000"


def _parse_quantity(tok):
    tok = tok.strip()
    for ch in _SPACE_CHARS + ",_'":
        tok = tok.replace(ch, "")
    if tok.startswith("+"):
        tok = tok[1:]
    if tok[:1] in "xX" and tok[1:].isdigit():
        tok = tok[1:]
    if tok.isdigit():
        return int(tok)
    parts = tok.split(".")
    if len(parts) >= 2 and parts[0].isdigit() and len(parts[0]) <= 3 and \
            all(len(x) == 3 and x.isdigit() for x in parts[1:]):
        return int("".join(parts))
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit() and \
            int(parts[1]) == 0:
        return int(parts[0])
    return None


def _normalize_line(line):
    for ch in _SPACE_CHARS:
        line = line.replace(ch, " ")
    return line


def parse_stock_file(sde, path):
    """Parse `{Item Name} {Quantity} [anything]` lines into typeID -> qty."""
    result = {}
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        lines = fh.read().splitlines()
    names = sde.name_to_id
    lower = getattr(sde, "_lower_names", None)
    if lower is None:
        lower = {}
        for n, tid in names.items():
            lower.setdefault(n.lower(), tid)
        sde._lower_names = lower

    def lookup(name):
        name = name.strip()
        if name in names:
            return names[name]
        return lower.get(name.lower())

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        found = None
        if "\t" in line:
            fields = [f.strip() for f in line.split("\t")]
            if len(fields) >= 2:
                tid = lookup(_normalize_line(fields[0]))
                qty = _parse_quantity(fields[1].replace(" ", ""))
                if tid is not None and qty is not None:
                    found = (tid, qty)
        if found is None:
            tokens = _normalize_line(line).split()
            for i in range(len(tokens) - 1, 0, -1):
                qty = _parse_quantity(tokens[i])
                if qty is None:
                    continue
                tid = lookup(" ".join(tokens[:i]))
                if tid is not None:
                    found = (tid, qty)
                    break
        if found is None:
            continue
        tid, qty = found
        result[tid] = result.get(tid, 0) + qty
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="EVE Online industry helper")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--material-efficiency", "-me", dest="material_efficiency",
                   type=int, default=0, help="Material efficiency 0-10")
    p.add_argument("--time-efficiency", "-te", dest="time_efficiency",
                   type=int, default=0, help="Time efficiency, even 0-20")
    p.add_argument("--display-waste", "-waste", dest="display_waste",
                   action="store_true", help="Show waste column")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--skill", type=int, default=5, help="Skill level 1-5")
    p = sub.add_parser("plan", help="Create a build plan")
    p.add_argument("build", help="Build string")
    p.add_argument("--config", help="YAML build config file")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--output", required=True, help="Output directory")
    p.add_argument("--build-all", dest="build_all", action="store_true",
                   help="Build all buildable components in the tree")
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
    return 2


if __name__ == "__main__":
    sys.exit(main())
