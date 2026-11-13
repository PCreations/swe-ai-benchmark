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
INVENTION = 8
REVERSE_ENGINEERING = 7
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
RELIC_QUALITIES = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]
BASE_ME, BASE_TE = 2, 4
TECH_LEVELS = {1: "Tech I", 2: "Tech II", 14: "Tech III"}


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if os.path.exists(path):
        fh = bz2.open(path, "rt", encoding="utf-8", newline="")
    else:
        plain = path[:-4] if path.endswith(".bz2") else path
        fh = open(plain, "r", encoding="utf-8", newline="")
    with fh:
        return list(csv.DictReader(fh))


def to_int(v, default=None):
    if v is None or v == "" or v == "None":
        return default
    try:
        return int(v)
    except ValueError:
        try:
            return int(float(v))
        except ValueError:
            return default


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    if not os.path.exists(path):
        return {}
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): str(v) for k, v in data.items()}
    except ImportError:
        pass
    out = {}
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            k, v = line.rsplit(":", 1)
            out[k.strip().strip("'\"")] = v.strip().strip("'\"")
    return out


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_ids = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(r["typeID"])
            self.types[tid] = r
            if r.get("published") == "1":
                self.name_to_ids.setdefault(r["typeName"], []).append(tid)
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
        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.times[(to_int(r["typeID"]), to_int(r["activityID"]))] = to_int(r["time"], 0)
        self.bp_products = {}  # (bp, act) -> [(product, qty)]
        self.product_bps = {}  # product -> [(bp, act)]
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod, qty = to_int(r["typeID"]), to_int(r["productTypeID"]), to_int(r["quantity"], 0)
            self.bp_products.setdefault((bp, act), []).append((prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))
        self.materials = {}  # (bp, act) -> [(mat, qty)]
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (to_int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (to_int(r["materialTypeID"]), to_int(r["quantity"], 0))
            )
        self.ship_volumes = load_ship_volumes(path)
        self._inv = None

    def invention_data(self):
        """Lazily load invention / reverse-engineering tables."""
        if self._inv is not None:
            return self._inv
        acts = INVENTION_ACTIVITIES
        inv = {"products": {}, "sources": {}, "materials": {}, "skills": {}, "prob": {}}
        for r in read_csv(self.path, "industryActivityProducts.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in acts:
                continue
            src, prod = to_int(r["typeID"]), to_int(r["productTypeID"])
            inv["products"][(src, act, prod)] = to_int(r["quantity"], 0)
            inv["sources"].setdefault(prod, []).append((src, act))
        for r in read_csv(self.path, "industryActivityMaterials.csv.bz2"):
            act = to_int(r["activityID"])
            if act in acts:
                inv["materials"].setdefault((to_int(r["typeID"]), act), []).append(
                    (to_int(r["materialTypeID"]), to_int(r["quantity"], 0))
                )
        for r in read_csv(self.path, "industryActivitySkills.csv.bz2"):
            act = to_int(r["activityID"])
            if act in acts:
                inv["skills"].setdefault((to_int(r["typeID"]), act), []).append(
                    (to_int(r["skillID"]), to_int(r["level"], 0))
                )
        try:
            rows = read_csv(self.path, "industryActivityProbabilities.csv.bz2")
        except FileNotFoundError:
            rows = []
        for r in rows:
            act = to_int(r["activityID"])
            if act in acts:
                try:
                    pr = float(r["probability"])
                except (TypeError, ValueError):
                    continue
                inv["prob"][(to_int(r["typeID"]), act, to_int(r["productTypeID"]))] = pr
        self._inv = inv
        return inv

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t) and t.get("published") == "1"

    def recipe_for_product(self, prod):
        cands = self.product_bps.get(prod, [])
        if not cands:
            return None
        cands = sorted(cands, key=lambda c: (not self.is_published(c[0]), c[1], c[0]))
        return cands[0]

    def is_buildable(self, tid):
        return any(self.is_published(bp) for bp, _ in self.product_bps.get(tid, []))

    def category_group(self, tid):
        t = self.types[tid]
        g = self.groups.get(to_int(t["groupID"]), {})
        c = self.categories.get(to_int(g.get("categoryID")), {})
        return c.get("categoryName", "None"), g.get("groupName", "None")

    def market_path(self, tid):
        mg = to_int(self.types[tid].get("marketGroupID"))
        parts, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            parts.append(row["marketGroupName"])
            mg = to_int(row.get("parentGroupID"))
        if not parts:
            return "None"
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg)
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return TECH_LEVELS.get(mg, "Tech I")

    def volume(self, tid):
        cat, grp = self.category_group(tid)
        if cat == "Ship" and grp in self.ship_volumes:
            return format_volume(self.ship_volumes[grp])
        return format_volume(self.types[tid].get("volume", "0"))


def format_volume(v):
    try:
        d = Decimal(str(v).strip())
    except InvalidOperation:
        return str(v)
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    whole, _, frac = s.partition(".")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{whole}.{frac}"


def render_table(headers, rows, aligns):
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)) + " |"]
    seps = []
    for i, a in enumerate(aligns):
        w = widths[i] + 2
        if a == "center":
            seps.append(":" + "-" * (w - 2) + ":")
        elif a == "right":
            seps.append("-" * (w - 1) + ":")
        else:
            seps.append("-" * w)
    lines.append("|" + "|".join(seps) + "|")
    for row in rows:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(row)) + " |")
    return lines


def resolve(sde, name):
    """Return (product, blueprint, activity) for a product or blueprint name."""
    ids = sde.name_to_ids.get(name)
    if not ids:
        return None
    for tid in sorted(ids):
        for a in BUILD_ACTIVITIES:
            if (tid, a) in sde.bp_products:
                return sde.bp_products[(tid, a)][0][0], tid, a
    for tid in sorted(ids):
        rec = sde.recipe_for_product(tid)
        if rec:
            return tid, rec[0], rec[1]
    return None


def material_amount(qty, me, runs=1):
    """ceil(max(1, qty * (1 - ME/100) * runs)) using exact arithmetic."""
    if qty <= 0:
        return 0
    return math.ceil(max(Fraction(1), Fraction(qty) * (100 - me) / 100 * runs))


def me_type(v):
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: {v!r}")
    if not 0 <= n <= 10:
        raise argparse.ArgumentTypeError("material efficiency must be an integer in [0,10]")
    return n


def te_type(v):
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: {v!r}")
    if not 0 <= n <= 20 or n % 2:
        raise argparse.ArgumentTypeError("time efficiency must be an even integer in [0,20]")
    return n


def cmd_recipe(args):
    sde = SDE(args.sde)
    name = args.name
    if name not in sde.name_to_ids:
        print(f"Error: no published item named '{name}'", file=sys.stderr)
        return 1
    res = resolve(sde, name)
    if res is None:
        print(f"Error: '{name}' has no manufacturing or reaction recipe", file=sys.stderr)
        return 1
    product, bp, act = res

    out_qty = 0
    for p, q in sde.bp_products[(bp, act)]:
        if p == product:
            out_qty = q
            break
    te = getattr(args, "time_efficiency", 0) or 0
    me = getattr(args, "material_efficiency", 0) or 0
    if act != MANUFACTURING:
        me = 0
    secs = Fraction(sde.times.get((bp, act), 0)) * (100 - te) / 100
    run_time = math.ceil(math.ceil(secs) / 60)
    show_waste = bool(getattr(args, "display_waste", False))

    mats = {}
    for m, q in sde.materials.get((bp, act), []):
        mats[m] = mats.get(m, 0) + q
    rows = []
    for m, q in mats.items():
        mname = sde.types[m]["typeName"] if m in sde.types else str(m)
        need = material_amount(q, me)
        row = [mname, str(need)]
        if show_waste:
            row.append(str(material_amount(q, 0) - need))
        row.append("Yes" if sde.is_buildable(m) else "No")
        rows.append(tuple(row))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    cat, grp = sde.category_group(product)
    lines = [
        f"ITEM: {sde.types[product]['typeName']} ({product})",
        f"Group: {cat} > {grp}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {sde.volume(product)}",
        "",
        "Recipe:",
        f"Activity: {'Reactions' if act == REACTIONS else 'Manufacturing'}",
        f"Output Quantity: {out_qty}",
        f"Run Time: {run_time}",
    ]
    if show_waste:
        lines += render_table(["Item", "Quantity", "Waste", "Buildable"], rows,
                              ["center", "center", "center", "right"])
    else:
        lines += render_table(["Item", "Quantity", "Buildable"], rows, ["center", "center", "right"])
    print("\n".join(lines))
    return 0


def relic_quality(name):
    words = name.split()
    for i, (q, chance, runs) in enumerate(RELIC_QUALITIES):
        if words and words[0] == q:
            return i, chance, runs
    for i, (q, chance, runs) in enumerate(RELIC_QUALITIES):
        if q in words:
            return i, chance, runs
    return None


def fixed_table(widths, headers, rows):
    def line(cells):
        return "|" + "|".join(" " + c.ljust(w - 1) for c, w in zip(cells, widths)) + "|"

    out = [line(headers), "|" + "|".join("-" * w for w in widths) + "|"]
    out += [line(r) for r in rows]
    return out


def sort_names(names):
    return sorted(names, key=lambda n: (n.lower(), n))


def resolve_invention(sde, name):
    """Return (product, invented_blueprint) for a product or blueprint name."""
    inv = sde.invention_data()
    ids = sorted(sde.name_to_ids.get(name, []))
    # Name is the invented blueprint itself
    for tid in ids:
        if tid in inv["sources"] and (tid, MANUFACTURING) in sde.bp_products:
            return sde.bp_products[(tid, MANUFACTURING)][0][0], tid
    # Name is the product: find a manufacturing blueprint that is invented
    for tid in ids:
        bps = [bp for bp, a in sde.product_bps.get(tid, []) if a == MANUFACTURING]
        bps.sort(key=lambda b: (not sde.is_published(b), b))
        for bp in bps:
            if bp in inv["sources"]:
                return tid, bp
    for tid in ids:
        if tid in inv["sources"]:
            prods = sde.bp_products.get((tid, MANUFACTURING))
            return (prods[0][0] if prods else tid), tid
    return None


def cmd_invention(args):
    sde = SDE(args.sde)
    name = args.name
    if name not in sde.name_to_ids:
        print(f"Error: no published item named '{name}'", file=sys.stderr)
        return 1
    res = resolve_invention(sde, name)
    if res is None:
        print(f"Error: '{name}' cannot be invented or reverse engineered", file=sys.stderr)
        return 1
    product, target_bp = res
    inv = sde.invention_data()
    sources = sorted(
        set(inv["sources"][target_bp]),
        key=lambda s: (not sde.is_published(s[0]), s[1] != INVENTION, s[0]),
    )
    tech = sde.tech_level(product)
    relic_sources = [s for s in sources if relic_quality(sde.types.get(s[0], {}).get("typeName", "")) is not None
                     and (tech == "Tech III" or s[1] == REVERSE_ENGINEERING
                          or sde.category_group(s[0])[0] != "Blueprint")]
    is_t3 = tech == "Tech III" or (tech != "Tech II" and bool(relic_sources))
    if is_t3:
        tech = "Tech III"
        if relic_sources:
            pub = [s for s in relic_sources if sde.is_published(s[0])]
            relic_sources = pub or relic_sources
        else:
            relic_sources = sources
        primary = relic_sources[0]
    else:
        tech = "Tech II"
        primary = sources[0]
    src, act = primary
    level = args.skill

    def tname(t):
        return sde.types[t]["typeName"] if t in sde.types else str(t)

    mats = inv["materials"].get((src, act), [])
    datacores = sort_names({tname(m) for m, _ in mats})
    per_run = mats[0][1] if mats else 0
    skills = inv["skills"].get((src, act), [])
    skill_names = sort_names({tname(sk) for sk, _ in skills})
    n_enc = sum(1 for sk, _ in skills if "Encryption Methods" in tname(sk))
    n_sci = len(skills) - n_enc
    # Accumulate per-skill contributions in floating point (matches reference rounding).
    skill_factor = 1
    for _ in range(n_sci):
        skill_factor += level / 30
    for _ in range(n_enc):
        skill_factor += level / 40
    time_min = math.ceil(sde.times.get((src, act), 0) / 60)

    def row_values(base, base_runs, dec):
        dname, dprob, druns, dme, dte = dec
        p = base * skill_factor * (1 + dprob / 100)
        p = min(1.0, max(0.0, p))
        pct = round(p * 100, 2)
        return [dname, f"{pct:.2f}", str(base_runs + druns), str(BASE_ME + dme), str(BASE_TE + dte)]

    decs = sorted(DECRYPTORS, key=lambda d: (d[0] != "None", d[0].lower(), d[0]))
    cat, grp = sde.category_group(product)
    lines = [
        f"ITEM: {tname(product)} ({product})",
        f"Group: {cat} > {grp}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {tname(src)} ({src})")
    lines += [
        f"Datacores: {', '.join(datacores)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {time_min}",
        "Probabilities:",
    ]
    rows = []
    if is_t3:
        relics = []
        for s in relic_sources:
            rn = tname(s[0])
            q = relic_quality(rn)
            if q is None:
                q = (len(RELIC_QUALITIES), inv["prob"].get((s[0], s[1], target_bp), 0.0),
                     inv["products"].get((s[0], s[1], target_bp), 0))
            relics.append((q[0], rn.lower(), rn, q[1], q[2]))
        relics.sort()
        for _, _, rn, chance, runs in relics:
            for dec in decs:
                rows.append([rn] + row_values(chance, runs, dec))
        lines += fixed_table([30, 33, 13, 6, 4, 4],
                             ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"], rows)
    else:
        base = inv["prob"].get((src, act, target_bp), 0.0)
        base_runs = inv["products"].get((src, act, target_bp), 0)
        for dec in decs:
            rows.append(row_values(base, base_runs, dec))
        lines += fixed_table([33, 13, 6, 4, 4],
                             ["Decryptor", "Probability", "Runs", "ME", "TE"], rows)
    print("\n".join(lines))
    return 0


DECRYPTOR_NAMES = {d[0]: d for d in DECRYPTORS}


def parse_build_string(sde, text):
    """Parse a build string into a dict describing the requested build."""
    tokens = text.split()
    count = 1
    if tokens and len(tokens[-1]) > 1 and tokens[-1][0] in "xX" and tokens[-1][1:].isdigit():
        count = int(tokens[-1][1:])
        tokens = tokens[:-1]
    if not tokens:
        raise ValueError("empty build string")

    def is_int(t):
        return t.lstrip("+-").isdigit()

    def known(name):
        return name in sde.name_to_ids

    n = len(tokens)
    # Invention / reverse engineering: <name> <runs> <decryptor|None> [<relic>]
    for i in range(1, n):
        if not is_int(tokens[i]):
            continue
        name = " ".join(tokens[:i])
        if not known(name):
            continue
        rest = tokens[i + 1:]
        for j in range(1, len(rest) + 1):
            dec = " ".join(rest[:j])
            if dec not in DECRYPTOR_NAMES:
                continue
            relic = " ".join(rest[j:])
            if relic and not known(relic):
                continue
            return {"kind": "re" if relic else "invention", "name": name,
                    "runs": int(tokens[i]), "decryptor": dec,
                    "relic": relic or None, "count": count}
    # Normal: <name> <runs> <me> <te>
    if n >= 4 and all(is_int(t) for t in tokens[-3:]) and known(" ".join(tokens[:-3])):
        return {"kind": "normal", "name": " ".join(tokens[:-3]), "runs": int(tokens[-3]),
                "me": int(tokens[-2]), "te": int(tokens[-1]), "count": count}
    # Item: <name> [<runs>]
    if n >= 2 and is_int(tokens[-1]) and known(" ".join(tokens[:-1])):
        return {"kind": "normal", "name": " ".join(tokens[:-1]), "runs": int(tokens[-1]),
                "me": 0, "te": 0, "count": count}
    if known(" ".join(tokens)):
        return {"kind": "normal", "name": " ".join(tokens), "runs": 1, "me": 0, "te": 0,
                "count": count}
    raise ValueError(f"could not parse build string '{text}'")


def load_yaml(path):
    import yaml  # type: ignore

    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def invention_plan(sde, target_bp, relic_name, decryptor, level):
    """Return (source_type, activity, probability, runs_per_bp, me, te)."""
    inv = sde.invention_data()
    sources = sorted(
        set(inv["sources"].get(target_bp, [])),
        key=lambda s: (not sde.is_published(s[0]), s[1] != INVENTION, s[0]),
    )
    if not sources:
        raise ValueError("item cannot be invented or reverse engineered")
    if relic_name:
        ids = set(sde.name_to_ids.get(relic_name, []))
        match = [s for s in sources if s[0] in ids]
        if not match:
            raise ValueError(f"'{relic_name}' cannot be used to produce this blueprint")
        src, act = match[0]
        q = relic_quality(relic_name)
        if q is not None:
            base, base_runs = q[1], q[2]
        else:
            base = inv["prob"].get((src, act, target_bp), 0.0)
            base_runs = inv["products"].get((src, act, target_bp), 0)
    else:
        src, act = sources[0]
        base = inv["prob"].get((src, act, target_bp), 0.0)
        base_runs = inv["products"].get((src, act, target_bp), 0)
    skills = inv["skills"].get((src, act), [])

    def tname(t):
        return sde.types[t]["typeName"] if t in sde.types else str(t)

    n_enc = sum(1 for sk, _ in skills if "Encryption Methods" in tname(sk))
    n_sci = len(skills) - n_enc
    factor = 1
    for _ in range(n_sci):
        factor += level / 30
    for _ in range(n_enc):
        factor += level / 40
    _, dprob, druns, dme, dte = DECRYPTOR_NAMES[decryptor]
    p = min(1.0, max(0.0, base * factor * (1 + dprob / 100)))
    return src, act, p, base_runs + druns, BASE_ME + dme, BASE_TE + dte


def format_float(d):
    s = format(d.normalize(), "f") if d != 0 else "0"
    if "." not in s:
        s += ".0"
    return s


def material_volume(sde, tid):
    try:
        return Decimal(sde.volume(tid))
    except (InvalidOperation, KeyError):
        return Decimal(0)


def cmd_plan(args):
    try:
        cfg = load_yaml(args.config) if args.config else {}
    except Exception as exc:  # noqa: BLE001
        print(f"Error: could not read config: {exc}", file=sys.stderr)
        return 1
    te_bonus = to_int(cfg.get("te_bonus"), 0) or 0
    level = to_int(cfg.get("invention_skill"), 5) or 5
    build_all = bool(getattr(args, "build_all", False))
    try:
        sd = cfg.get("split_days", 3)
        split_days = Fraction(str(3 if sd is None else sd))
        comp = cfg.get("component_bpo_defaults") or {}
        comp_me = to_int(comp.get("me"), 10)
        comp_te = to_int(comp.get("te"), 20)
    except (ValueError, TypeError, AttributeError) as exc:
        print(f"Error: invalid config: {exc}", file=sys.stderr)
        return 1
    if split_days <= 0 or not 0 <= comp_me <= 10 or not 0 <= comp_te <= 20:
        print("Error: invalid config values", file=sys.stderr)
        return 1
    split_days = min(Fraction(30), split_days)
    sde = SDE(args.sde)
    try:
        build = parse_build_string(sde, args.build)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    name, runs, count = build["name"], build["runs"], build["count"]
    if runs < 1 or count < 1:
        print("Error: runs and job count must be positive", file=sys.stderr)
        return 1

    try:
        stocks = parse_stock_file(sde, args.stocks) if args.stocks else {}
        targets = parse_stock_file(sde, args.targets) if args.targets else {}
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    consumed = {}  # tid -> total quantity used by jobs / invention
    produced = {}  # tid -> total quantity output by jobs

    def consume(tid, qty):
        if qty > 0:
            consumed[tid] = consumed.get(tid, 0) + qty

    def add_invention(src, iact, attempts, decryptor, relic):
        inv = sde.invention_data()
        for m, q in inv["materials"].get((src, iact), []):
            consume(m, q * attempts)
        if decryptor != "None":
            ids = sorted(sde.name_to_ids.get(decryptor, []))
            if ids:
                consume(ids[0], attempts)
        if relic or iact == REVERSE_ENGINEERING:
            consume(src, attempts)

    if build["kind"] == "normal":
        res = resolve(sde, name)
        if res is None:
            print(f"Error: '{name}' has no manufacturing or reaction recipe", file=sys.stderr)
            return 1
        product, bp, act = res
        me, te = build["me"], build["te"]
    else:
        res = resolve_invention(sde, name)
        if res is None:
            print(f"Error: '{name}' cannot be invented or reverse engineered", file=sys.stderr)
            return 1
        product, bp = res
        act = MANUFACTURING
        try:
            src, iact, prob, bp_runs, me, te = invention_plan(
                sde, bp, build["relic"], build["decryptor"], level)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if prob <= 0 or bp_runs <= 0:
            print("Error: invention is impossible for this item", file=sys.stderr)
            return 1
        # Each successful blueprint holds bp_runs runs and may be reused across jobs.
        successes = math.ceil(Fraction(runs * count, bp_runs))
        attempts = math.ceil(successes / prob - 1e-9)
        add_invention(src, iact, attempts, build["decryptor"], build["relic"])

    def tname(t):
        return sde.types[t]["typeName"] if t in sde.types else str(t)

    def job_secs(b, a, n, t_e):
        return (Fraction(sde.times.get((b, a), 0)) * n * (100 - t_e) / 100
                * (100 - te_bonus) / 100)

    def job_days(b, a, n, t_e):
        secs = job_secs(b, a, n, t_e)
        d = Decimal(secs.numerator) / Decimal(secs.denominator) / Decimal(86400)
        return d.quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")

    def split(b, a, n, t_e):
        """Return list of (runs, count) for a job of n runs."""
        if n <= 1:
            return [(n, 1)]
        dpr = job_secs(b, a, 1, t_e) / 86400
        if dpr <= 0 or n * dpr < split_days:
            return [(n, 1)]
        max_runs = max(1, math.ceil(split_days / dpr) - 1)
        t = math.ceil(Fraction(n, max_runs))
        B, x = n // t, n % t
        if B + 1 == max_runs and x > Fraction(t, 2) and n // (t + 1) + 1 < max_runs:
            t += 1
            B, x = n // t, n % t
        out = []
        if x:
            out.append((B + 1, x))
        if t - x and B > 0:
            out.append((B, t - x))
        return out

    def is_t1_capital(tid):
        cat, grp = sde.category_group(tid)
        if cat != "Ship" or sde.tech_level(tid) != "Tech I":
            return False
        try:
            return float(sde.ship_volumes.get(grp, 0)) >= 1300000
        except ValueError:
            return False

    jobs = []

    def out_qty_of(b, a, tid):
        return sum(q for p, q in sde.bp_products.get((b, a), []) if p == tid) or 1

    def run_jobs(b, a, job_list, m_e, t_e):
        if a != MANUFACTURING:
            m_e = 0
        for n, c in job_list:
            jobs.append([tname(b), n, job_days(b, a, n, t_e), c])
            for m, q in sde.materials.get((b, a), []):
                if q <= 0:
                    continue
                per_job = max(n, math.ceil(Fraction(q) * (100 - m_e) / 100 * n))
                consume(m, per_job * c)

    # Buildable stock targets are always built; with --build-all every buildable
    # component is built as well.
    target_build = {t for t in targets if t == product or sde.is_buildable(t)}

    def expandable(m):
        return build_all or m in target_build

    # Determine build order (consumers before producers).
    order = []
    state = {}

    def visit(tid, b, a):
        state[tid] = 1
        for m, q in sde.materials.get((b, a), []):
            if q <= 0 or m == product or state.get(m) == 1 or not expandable(m):
                continue
            if m not in state:
                rec = sde.recipe_for_product(m)
                if rec is None or not sde.is_buildable(m):
                    continue
                visit(m, rec[0], rec[1])
        state[tid] = 2
        order.append(tid)

    visit(product, bp, act)
    for t in sorted(target_build):
        if t not in state:
            rec = sde.recipe_for_product(t)
            if rec is not None:
                visit(t, rec[0], rec[1])
    order.reverse()
    built = set(order)
    if product not in target_build:
        order.remove(product)

    top_jobs = []
    for n, c in split(bp, act, runs, te):
        top_jobs.append((n, c * count))
    run_jobs(bp, act, top_jobs, me, te)

    for tid in order:
        need = (consumed.get(tid, 0) + targets.get(tid, 0)
                - stocks.get(tid, 0) - produced.get(tid, 0))
        if need <= 0:
            continue
        b, a = (bp, act) if tid == product else sde.recipe_for_product(tid)
        out_qty = out_qty_of(b, a, tid)
        n = math.ceil(Fraction(need, out_qty))
        inv_bp = None
        if tid in targets and a == MANUFACTURING:
            inv = sde.invention_data()
            if b in inv["sources"]:
                inv_bp = b
        if inv_bp is not None:
            try:
                src, iact, prob, bp_runs, c_me, c_te = invention_plan(
                    sde, inv_bp, None, "None", level)
            except ValueError:
                inv_bp = None
            else:
                if prob > 0 and bp_runs > 0:
                    successes = math.ceil(Fraction(n, bp_runs))
                    attempts = math.ceil(successes / prob - 1e-9)
                    add_invention(src, iact, attempts, "None", None)
                else:
                    inv_bp = None
        if inv_bp is None:
            if a == REACTIONS or is_t1_capital(tid):
                c_me, c_te = 0, 0
            else:
                c_me, c_te = comp_me, comp_te
        produced[tid] = produced.get(tid, 0) + n * out_qty
        run_jobs(b, a, split(b, a, n, c_te), c_me, c_te)

    os.makedirs(args.output, exist_ok=True)
    mat_rows = []
    names = set(consumed) | set(produced) | set(stocks) | set(targets)
    for tid in names:
        start = stocks.get(tid, 0)
        made = produced.get(tid, 0)
        used = consumed.get(tid, 0)
        qty = 0
        if tid not in built:
            qty = max(0, used + targets.get(tid, 0) - start - made)
        left = start + made + qty - used
        if qty == 0 and left == start:
            continue
        vol = material_volume(sde, tid) * qty
        mat_rows.append([tname(tid), str(qty), format_float(vol), str(start), str(left)])
    mat_rows.sort(key=lambda r: r[0])
    with open(os.path.join(args.output, "materials.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        w.writerows(mat_rows)
    merged = {}
    for r in jobs:
        key = (r[0], r[1], r[2])
        merged[key] = merged.get(key, 0) + r[3]
    jobs = [[k[0], k[1], k[2], c] for k, c in merged.items()]
    jobs.sort(key=lambda r: (r[0], r[1], r[3], r[2]))
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for r in jobs:
            w.writerow([r[0], r[1], format(float(r[2])), r[3]])
    return 0


def parse_stock_file(sde, path):
    """Parse '{Item Name} {Quantity} [anything]' lines into {typeID: qty}."""
    out = {}
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            tokens = line.split()
            found = None
            for i in range(len(tokens) - 1, 0, -1):
                qtok = tokens[i].replace(",", "").replace("_", "")
                if not qtok.lstrip("+-").isdigit():
                    continue
                nm = " ".join(tokens[:i])
                if nm in sde.name_to_ids:
                    found = (nm, int(qtok))
                    break
            if found is None:
                for i in range(len(tokens) - 1, 0, -1):
                    qtok = tokens[i].replace(",", "")
                    try:
                        q = int(Decimal(qtok))
                    except (InvalidOperation, ValueError):
                        continue
                    nm = " ".join(tokens[:i])
                    if nm in sde.name_to_ids:
                        found = (nm, q)
                        break
            if found is None:
                raise ValueError(f"{path}:{lineno}: could not parse stock line '{line}'")
            nm, q = found
            ids = sorted(sde.name_to_ids[nm])
            tid = ids[0]
            for cand in ids:
                if sde.is_buildable(cand) or cand in sde.product_bps:
                    tid = cand
                    break
            out[tid] = out.get(tid, 0) + max(0, q)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint typeName")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("-me", "--material-efficiency", type=me_type, default=0)
    p.add_argument("-te", "--time-efficiency", type=te_type, default=0)
    p.add_argument("-waste", "--display-waste", action="store_true")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", nargs="+", help="Exact product or blueprint typeName")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--skill", type=int, default=5, choices=range(1, 6), metavar="{1-5}")
    p = sub.add_parser("plan", help="Create a build plan")
    p.add_argument("build", nargs="+", help="Build string")
    p.add_argument("--config", required=False, default=None)
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--output", required=True, help="Output directory")
    p.add_argument("--build-all", action="store_true", dest="build_all")
    p.add_argument("--stocks", required=False, default=None, help="Stockpile file")
    p.add_argument("--targets", required=False, default=None, help="Stock targets file")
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
