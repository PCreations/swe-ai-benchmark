#!/usr/bin/env python3
"""EVE Online industry planning CLI based on the Static Data Export (SDE)."""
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


def _none(v):
    if v is None:
        return None
    v = v.strip()
    return None if v in ("", "None") else v


def _int(v):
    v = _none(v)
    if v is None:
        return None
    try:
        return int(v)
    except ValueError:
        return int(float(v))


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if os.path.exists(path):
        f = bz2.open(path, "rt", encoding="utf-8", newline="")
    else:
        plain = path[:-4] if path.endswith(".bz2") else path
        f = open(plain, "r", encoding="utf-8", newline="")
    with f:
        yield from csv.DictReader(f)


def load_yaml_simple(path):
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        data = {}
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].rstrip()
                if not line or ":" not in line:
                    continue
                k, v = line.rsplit(":", 1)
                k = k.strip().strip("'\"")
                v = v.strip()
                try:
                    data[k] = float(v)
                except ValueError:
                    data[k] = v
        return data


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = _int(r["typeID"])
            published = _int(r.get("published")) == 1
            self.types[tid] = {
                "id": tid,
                "name": r["typeName"],
                "groupID": _int(r["groupID"]),
                "volume": _none(r.get("volume")),
                "marketGroupID": _int(r.get("marketGroupID")),
                "published": published,
            }
            if published:
                self.name_to_id.setdefault(r["typeName"], tid)

        self.groups = {}
        for r in read_csv(path, "invGroups.csv.bz2"):
            self.groups[_int(r["groupID"])] = (r["groupName"], _int(r["categoryID"]))
        self.categories = {}
        for r in read_csv(path, "invCategories.csv.bz2"):
            self.categories[_int(r["categoryID"])] = r["categoryName"]
        self.market_groups = {}
        for r in read_csv(path, "invMarketGroups.csv.bz2"):
            self.market_groups[_int(r["marketGroupID"])] = (
                r["marketGroupName"],
                _int(r.get("parentGroupID")),
            )
        self.meta_groups = {}
        for r in read_csv(path, "invMetaGroups.csv.bz2"):
            self.meta_groups[_int(r["metaGroupID"])] = r["metaGroupName"]
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta_types[_int(r["typeID"])] = _int(r.get("metaGroupID"))

        # blueprint -> {activity: (product, qty)}; product -> [(blueprint, activity)]
        self.bp_products = {}
        self.product_bps = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = _int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp = _int(r["typeID"])
            prod = _int(r["productTypeID"])
            qty = _int(r["quantity"])
            self.bp_products.setdefault(bp, {})[act] = (prod, qty)
            self.product_bps.setdefault(prod, []).append((bp, act))
        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            act = _int(r["activityID"])
            if act in BUILD_ACTIVITIES:
                self.times[(_int(r["typeID"]), act)] = _int(r["time"]) or 0
        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = _int(r["activityID"])
            if act in BUILD_ACTIVITIES:
                self.materials.setdefault((_int(r["typeID"]), act), []).append(
                    (_int(r["materialTypeID"]), _int(r["quantity"]))
                )

        vol_path = os.path.join(path, "ship_volumes.yaml")
        self.ship_volumes = load_yaml_simple(vol_path) if os.path.exists(vol_path) else {}

    # --- helpers -----------------------------------------------------------
    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def blueprints_for(self, product_id):
        """Published blueprints that produce the product, ordered by preference."""
        cands = self.product_bps.get(product_id, [])
        pub = [c for c in cands if self.is_published(c[0])]
        cands = pub or cands
        return sorted(cands, key=lambda c: (c[1] != MANUFACTURING, c[0]))

    def is_buildable(self, tid):
        return bool(self.blueprints_for(tid))

    def category_group(self, tid):
        gname, cid = self.groups.get(self.types[tid]["groupID"], ("Unknown", None))
        return self.categories.get(cid, "Unknown"), gname

    def market_path(self, tid):
        mg = self.types[tid]["marketGroupID"]
        parts = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            name, parent = self.market_groups[mg]
            parts.append(name)
            mg = parent
        return " > ".join(reversed(parts)) if parts else "None"

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg, "") if mg is not None else ""
        if "Tech III" in name:
            return "Tech III"
        if "Tech II" in name:
            return "Tech II"
        return "Tech I"

    def volume(self, tid):
        cat, group = self.category_group(tid)
        if cat == "Ship" and group in self.ship_volumes:
            return Decimal(str(self.ship_volumes[group]))
        v = self.types[tid]["volume"]
        try:
            return Decimal(v) if v is not None else Decimal(0)
        except InvalidOperation:
            return Decimal(0)


def format_volume(v):
    """Format with trailing zeros stripped, but at least two decimal places."""
    s = format(v.normalize(), "f")
    if "." in s:
        whole, frac = s.split(".")
    else:
        whole, frac = s, ""
    frac = frac.rstrip("0")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{whole}.{frac}"


def resolve(sde, name):
    tid = sde.name_to_id.get(name)
    if tid is None:
        return None
    # Is it a blueprint?
    if tid in sde.bp_products:
        acts = sde.bp_products[tid]
        act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
        product, _ = acts[act]
        return tid, act, product
    bps = sde.blueprints_for(tid)
    if not bps:
        return None
    bp, act = bps[0]
    return bp, act, tid


def material_amount(qty, me, runs=1):
    """Materials needed for `runs` runs at the given material efficiency."""
    return math.ceil(max(Fraction(1), Fraction(qty) * (1 - Fraction(me, 100)) * runs))


def _me_type(v):
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer value: '{v}'")
    if not 0 <= n <= 10:
        raise argparse.ArgumentTypeError("material efficiency must be an integer in [0, 10]")
    return n


def _te_type(v):
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer value: '{v}'")
    if not 0 <= n <= 20 or n % 2:
        raise argparse.ArgumentTypeError("time efficiency must be an even integer in [0, 20]")
    return n


def cmd_recipe(args):
    sde = SDE(args.sde)
    res = resolve(sde, args.name)
    if res is None:
        print(f"Error: no buildable product or blueprint named '{args.name}'", file=sys.stderr)
        return 1
    bp, act, product = res
    _, out_qty = sde.bp_products[bp][act]
    cat, group = sde.category_group(product)
    me = getattr(args, "material_efficiency", 0) or 0
    te = getattr(args, "time_efficiency", 0) or 0
    show_waste = bool(getattr(args, "display_waste", False))
    seconds = Fraction(sde.times.get((bp, act), 0)) * (1 - Fraction(te, 100))
    run_time = math.ceil(math.ceil(seconds) / 60)

    lines = [
        f"ITEM: {sde.types[product]['name']} ({product})",
        f"Group: {cat} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {format_volume(sde.volume(product))}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {out_qty}",
        f"Run Time: {run_time}",
    ]
    if show_waste:
        lines += ["| Item | Quantity | Waste | Buildable |", "|:-:|:---:|:---:|---:|"]
    else:
        lines += ["| Item | Quantity | Buildable |", "|:-:|:---:|---:|"]
    mats = []
    for mid, qty in sde.materials.get((bp, act), []):
        t = sde.types.get(mid)
        mname = t["name"] if t else str(mid)
        if act == MANUFACTURING:
            need = material_amount(qty, me)
            waste = need - material_amount(qty, 10)
        else:
            need, waste = qty, 0
        mats.append((mname, need, waste, "Yes" if sde.is_buildable(mid) else "No"))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))
    for mname, qty, waste, b in mats:
        if show_waste:
            lines.append(f"| {mname} | {qty} | {waste} | {b} |")
        else:
            lines.append(f"| {mname} | {qty} | {b} |")
    print("\n".join(lines))
    return 0


REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (REVERSE_ENGINEERING, INVENTION)

# name: (probability multiplier %, runs, ME, TE)
DECRYPTORS = {
    "None": (0, 0, 0, 0),
    "Accelerant Decryptor": (20, 1, 2, 10),
    "Attainment Decryptor": (80, 4, -1, 4),
    "Augmentation Decryptor": (-40, 9, -2, 2),
    "Optimized Attainment Decryptor": (90, 2, 1, -2),
    "Optimized Augmentation Decryptor": (-10, 7, 2, 0),
    "Parity Decryptor": (50, 3, 1, -2),
    "Process Decryptor": (10, 0, 3, 6),
    "Symmetry Decryptor": (0, 2, 1, 8),
}
RELICS = {
    "Intact": (Fraction(26, 100), 20),
    "Malfunctioning": (Fraction(21, 100), 10),
    "Wrecked": (Fraction(14, 100), 3),
}
RELIC_ORDER = ["Intact", "Malfunctioning", "Wrecked"]


def _decryptor_order():
    # "None" first (as in the examples), then alphabetical.
    return sorted(DECRYPTORS, key=lambda n: (n != "None", n.lower(), n))


def load_invention(sde_path):
    """Load invention / reverse engineering activity data."""
    data = {"products": {}, "prob": {}, "time": {}, "mats": {}, "skills": {}}
    for r in read_csv(sde_path, "industryActivityProducts.csv.bz2"):
        act = _int(r["activityID"])
        if act in INVENTION_ACTIVITIES:
            data["products"].setdefault(_int(r["productTypeID"]), []).append(
                (_int(r["typeID"]), act, _int(r["quantity"]))
            )
    for r in read_csv(sde_path, "industryActivityProbabilities.csv.bz2"):
        act = _int(r["activityID"])
        if act in INVENTION_ACTIVITIES:
            v = _none(r.get("probability"))
            if v is not None:
                key = (_int(r["typeID"]), act, _int(r["productTypeID"]))
                data["prob"][key] = Fraction(Decimal(v))
    for r in read_csv(sde_path, "industryActivity.csv.bz2"):
        act = _int(r["activityID"])
        if act in INVENTION_ACTIVITIES:
            data["time"][(_int(r["typeID"]), act)] = _int(r["time"]) or 0
    for r in read_csv(sde_path, "industryActivityMaterials.csv.bz2"):
        act = _int(r["activityID"])
        if act in INVENTION_ACTIVITIES:
            data["mats"].setdefault((_int(r["typeID"]), act), []).append(
                (_int(r["materialTypeID"]), _int(r["quantity"]))
            )
    for r in read_csv(sde_path, "industryActivitySkills.csv.bz2"):
        act = _int(r["activityID"])
        if act in INVENTION_ACTIVITIES:
            data["skills"].setdefault((_int(r["typeID"]), act), []).append(
                (_int(r["skillID"]), _int(r["level"]))
            )
    return data


def fmt_pct(p):
    return f"{p * 100:.2f}"


def _relic_quality(name):
    q = name.split(" ", 1)[0]
    return q if q in RELICS else None


def cmd_invention(args):
    sde = SDE(args.sde)
    inv = load_invention(args.sde)
    tid = sde.name_to_id.get(args.name)
    if tid is None:
        print(f"Error: no published type named '{args.name}'", file=sys.stderr)
        return 1
    # Resolve a blueprint name to its product.
    product = tid
    acts = sde.bp_products.get(tid)
    if acts:
        product = acts[MANUFACTURING if MANUFACTURING in acts else REACTIONS][0]

    # Sources (T1 blueprints / relics) that invent a blueprint of this product.
    sources = []
    for bp, _ in sde.blueprints_for(product):
        for src, iact, qty in inv["products"].get(bp, []):
            sources.append((src, iact, qty, bp))
    if not sources:
        print(f"Error: '{args.name}' cannot be invented", file=sys.stderr)
        return 1
    pub = [s for s in sources if sde.is_published(s[0])]
    sources = sorted(pub or sources, key=lambda s: (s[1] != INVENTION, s[0]))

    relics = [s for s in sources if _relic_quality(sde.types[s[0]]["name"])]
    is_t3 = sde.tech_level(product) == "Tech III" or (relics and len(relics) == len(sources))
    if is_t3:
        entries = relics or sources
        entries.sort(
            key=lambda s: (
                RELIC_ORDER.index(_relic_quality(sde.types[s[0]]["name"]) or "Wrecked")
                if _relic_quality(sde.types[s[0]]["name"])
                else len(RELIC_ORDER),
                sde.types[s[0]]["name"].lower(),
            )
        )
        primary = entries[0]
    else:
        primary = sources[0]
    src, act, base_runs, target_bp = primary

    mats = inv["mats"].get((src, act), [])
    datacores = [
        (m, q) for m, q in mats if sde.types.get(m, {}).get("name", "").startswith("Datacore")
    ] or mats
    dc_names = sorted(
        {sde.types[m]["name"] if m in sde.types else str(m) for m, _ in datacores},
        key=lambda n: (n.lower(), n),
    )
    per_run = datacores[0][1] if datacores else 0

    skill_names = sorted(
        {sde.types[s]["name"] if s in sde.types else str(s)
         for s, _ in inv["skills"].get((src, act), [])},
        key=lambda n: (n.lower(), n),
    )
    level = args.skill
    n_enc = sum(1 for n in skill_names if "Encryption" in n)
    n_sci = len(skill_names) - n_enc
    # Floating-point, term-by-term accumulation (matches the reference rounding).
    skill_factor = 1.0
    for _ in range(n_sci):
        skill_factor += level / 30
    for _ in range(n_enc):
        skill_factor += level / 40
    minutes = math.ceil(inv["time"].get((src, act), 0) / 60)

    cat, group = sde.category_group(product)
    lines = [
        f"ITEM: {sde.types[product]['name']} ({product})",
        f"Group: {cat} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {'Tech III' if is_t3 else 'Tech II'}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {sde.types[src]['name']} ({src})")
    lines += [
        f"Datacores: {', '.join(dc_names)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]

    def calc(base, runs, dname):
        pm, dr, dme, dte = DECRYPTORS[dname]
        p = float(base) * skill_factor * (1 + pm / 100)
        p = min(max(p, 0.0), 1.0)
        return [fmt_pct(p), runs + dr, 2 + dme, 4 + dte]

    def row(cells, widths):
        return "|" + "|".join(f" {c}".ljust(w) for c, w in zip(cells, widths)) + "|"

    if is_t3:
        widths = [30, 33, 13, 6, 4, 4]
        header = ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"]
    else:
        widths = [33, 13, 6, 4, 4]
        header = ["Decryptor", "Probability", "Runs", "ME", "TE"]
    lines.append(row(header, widths))
    lines.append("|" + "|".join("-" * w for w in widths) + "|")

    if is_t3:
        for s in entries:
            name = sde.types[s[0]]["name"]
            q = _relic_quality(name)
            if q:
                base, runs = RELICS[q]
            else:
                base, runs = inv["prob"].get((s[0], s[1], s[3]), Fraction(0)), s[2]
            for d in _decryptor_order():
                lines.append(row([name, d] + calc(base, runs, d), widths))
    else:
        base = inv["prob"].get((src, act, target_bp), Fraction(0))
        for d in _decryptor_order():
            lines.append(row([d] + calc(base, base_runs, d), widths))
    print("\n".join(lines))
    return 0


# --------------------------------------------------------------------------
# plan command
# --------------------------------------------------------------------------
def _skill_factor(sde, inv, src, act, level):
    names = [sde.types[s]["name"] if s in sde.types else str(s)
             for s, _ in inv["skills"].get((src, act), [])]
    names = sorted(set(names))
    factor = 1.0
    for n in names:
        if "Encryption" not in n:
            factor += level / 30
    for n in names:
        if "Encryption" in n:
            factor += level / 40
    return factor


def invention_source(sde, inv, product, relic_name=None):
    """Return (src, activity, base_runs, base_probability, target_bp)."""
    sources = []
    for bp, _ in sde.blueprints_for(product):
        for src, iact, qty in inv["products"].get(bp, []):
            sources.append((src, iact, qty, bp))
    if not sources:
        return None
    if relic_name is not None:
        rid = sde.name_to_id.get(relic_name)
        match = [s for s in sources if s[0] == rid]
        if not match:
            return None
        src, act, qty, bp = match[0]
        q = _relic_quality(relic_name)
        if q:
            base, runs = RELICS[q]
        else:
            base, runs = inv["prob"].get((src, act, bp), Fraction(0)), qty
        return src, act, runs, base, bp
    pub = [s for s in sources if sde.is_published(s[0])]
    sources = sorted(pub or sources, key=lambda s: (s[1] != INVENTION, s[0]))
    src, act, qty, bp = sources[0]
    q = _relic_quality(sde.types[src]["name"])
    if q:
        base, runs = RELICS[q]
    else:
        base, runs = inv["prob"].get((src, act, bp), Fraction(0)), qty
    return src, act, runs, base, bp


def parse_build_string(sde, text):
    """Parse a build string into a dict describing the build."""
    import re

    tokens = text.split()
    count = 1
    if tokens and re.fullmatch(r"[xX]\d+", tokens[-1]):
        count = int(tokens[-1][1:])
        tokens = tokens[:-1]
    s = " ".join(tokens)
    decs = "|".join(re.escape(d) for d in sorted(DECRYPTORS, key=len, reverse=True))

    def known(name):
        return sde.name_to_id.get(name) is not None

    # Reverse engineering: name runs decryptor relic
    for m in re.finditer(r" (\d+) (%s) (.+)$" % decs, s):
        name = s[: m.start()]
        if known(name) and known(m.group(3)):
            return dict(kind="invention", name=name, runs=int(m.group(1)),
                        decryptor=m.group(2), relic=m.group(3), count=count)
    m = re.fullmatch(r"(.+) (\d+) (%s)" % decs, s)
    if m and known(m.group(1)):
        return dict(kind="invention", name=m.group(1), runs=int(m.group(2)),
                    decryptor=m.group(3), relic=None, count=count)
    m = re.fullmatch(r"(.+) (\d+) (\d+) (\d+)", s)
    if m and known(m.group(1)):
        return dict(kind="normal", name=m.group(1), runs=int(m.group(2)),
                    me=int(m.group(3)), te=int(m.group(4)), count=count)
    m = re.fullmatch(r"(.+) (\d+)", s)
    if m and known(m.group(1)):
        return dict(kind="normal", name=m.group(1), runs=int(m.group(2)),
                    me=0, te=0, count=count)
    if known(s):
        return dict(kind="normal", name=s, runs=1, me=0, te=0, count=count)
    return None


def parse_stock_file(sde, path):
    """Parse '{Item Name} {Quantity} ...' lines into {typeID: quantity}."""
    import re

    out = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            tokens = line.split()
            if not tokens or tokens[0].startswith("#"):
                continue
            found = None
            for i in range(1, len(tokens)):
                qs = tokens[i].replace(",", "").replace("_", "")
                if not re.fullmatch(r"[+-]?\d+(\.0*)?", qs):
                    continue
                name = " ".join(tokens[:i])
                tid = sde.name_to_id.get(name)
                if tid is None:
                    tid = next((k for k, v in sde.name_to_id.items()
                                if k.lower() == name.lower()), None)
                if tid is not None:
                    found = (tid, int(float(qs)))
                    break
            if found:
                out[found[0]] = out.get(found[0], 0) + found[1]
    return out


def _fmt_buy_volume(v):
    v = v.quantize(Decimal("0.01")) if v != v.to_integral_value() else v
    s = format(v.normalize(), "f")
    if "." not in s:
        return s + ".0"
    whole, frac = s.split(".")
    frac = frac.rstrip("0") or "0"
    return f"{whole}.{frac}"


def cmd_plan(args):
    sde = SDE(args.sde)
    cfg = load_yaml_simple(args.config) if args.config else {}
    te_bonus = Fraction(str(cfg.get("te_bonus", 0) or 0)) / 100
    skill = int(cfg.get("invention_skill", 5) or 5)

    build = parse_build_string(sde, args.build)
    if build is None:
        print(f"Error: could not parse build string '{args.build}'", file=sys.stderr)
        return 1
    res = resolve(sde, build["name"])
    if res is None:
        print(f"Error: no buildable product named '{build['name']}'", file=sys.stderr)
        return 1
    bp, act, product = res
    runs, count = build["runs"], build["count"]

    to_buy = {}

    def add(tid, qty):
        if qty > 0:
            to_buy[tid] = to_buy.get(tid, 0) + qty

    if build["kind"] == "invention":
        inv = load_invention(args.sde)
        info = invention_source(sde, inv, product, build["relic"])
        if info is None:
            print(f"Error: '{build['name']}' cannot be invented", file=sys.stderr)
            return 1
        src, iact, base_runs, base_prob, target_bp = info
        bp, act = target_bp, MANUFACTURING
        pm, dr, dme, dte = DECRYPTORS[build["decryptor"]]
        me, te = 2 + dme, 4 + dte
        max_runs = max(1, base_runs + dr)
        prob = float(base_prob) * _skill_factor(sde, inv, src, iact, skill) * (1 + pm / 100)
        prob = min(max(prob, 0.0), 1.0)
        bps_needed = math.ceil(Fraction(runs * count, max_runs))
        attempts = math.ceil(bps_needed / prob) if prob > 0 else 0
        for mid, q in inv["mats"].get((src, iact), []):
            add(mid, q * attempts)
        if build["decryptor"] != "None":
            add(sde.name_to_id[build["decryptor"]], attempts)
        if build["relic"] is not None:
            add(src, attempts)
    else:
        me, te = build["me"], build["te"]

    split_days = float(cfg.get("split_days", 3) if cfg.get("split_days") is not None else 3)
    threshold = min(Fraction(30), Fraction(str(split_days)))
    comp = cfg.get("component_bpo_defaults") or {}
    if not isinstance(comp, dict):
        comp = {}
    comp_me = int(comp.get("me", 10) if comp.get("me") is not None else 10)
    comp_te = int(comp.get("te", 20) if comp.get("te") is not None else 20)

    def days_per_run(b, a, t):
        return (Fraction(sde.times.get((b, a), 0)) * (1 - Fraction(t, 100))
                * (1 - te_bonus) / 86400)

    def job_materials(b, a, m, r):
        out = []
        for mid, q in sde.materials.get((b, a), []):
            if a == MANUFACTURING:
                out.append((mid, max(r, math.ceil(Fraction(q) * (1 - Fraction(m, 100)) * r))))
            else:
                out.append((mid, q * r))
        return out

    jobs = {}
    demand = {}
    consumed = {}

    def add_jobs(b, a, m, t, n, cnt):
        for r, c in split_runs(n, days_per_run(b, a, t), threshold):
            secs = (Fraction(sde.times.get((b, a), 0)) * r
                    * (1 - Fraction(t, 100)) * (1 - te_bonus))
            d = round(float(secs / 86400), 2)
            key = (sde.types[b]["name"], r, str(d))
            jobs[key] = jobs.get(key, 0) + c * cnt
            for mid, q in job_materials(b, a, m, r):
                demand[mid] = demand.get(mid, 0) + q * c * cnt
                consumed[mid] = consumed.get(mid, 0) + q * c * cnt

    add_jobs(bp, act, me, te, runs, count)
    # Invention materials (datacores, decryptors, relics) are consumed too.
    for tid, q in to_buy.items():
        consumed[tid] = consumed.get(tid, 0) + q
    for tid, q in list(to_buy.items()):
        demand[tid] = demand.get(tid, 0) + q
    to_buy.clear()

    stock = parse_stock_file(sde, args.stocks) if getattr(args, "stocks", None) else {}
    targets = parse_stock_file(sde, args.targets) if getattr(args, "targets", None) else {}
    for tid, q in targets.items():
        if q > 0:
            demand[tid] = demand.get(tid, 0) + q
    start_stock = dict(stock)

    produced = {}
    inv_data = None
    build_all = getattr(args, "build_all", False)

    # Determine the set of items that will be built.
    roots = []
    if build_all:
        roots += [mid for mid, _ in sde.materials.get((bp, act), [])]
    roots += [tid for tid in targets if targets[tid] > 0]
    build_set = set()
    stack = [t for t in roots if t != product and sde.is_buildable(t)]
    if build_all:
        while stack:
            tid = stack.pop()
            if tid in build_set:
                continue
            build_set.add(tid)
            b, a = sde.blueprints_for(tid)[0]
            for mid, _ in sde.materials.get((b, a), []):
                if mid != product and sde.is_buildable(mid) and mid not in build_set:
                    stack.append(mid)
    else:
        build_set = set(stack)

    order, state = [], {}

    def visit(tid):
        if state.get(tid):
            return
        state[tid] = 1
        b, a = sde.blueprints_for(tid)[0]
        for mid, _ in sde.materials.get((b, a), []):
            if mid in build_set:
                visit(mid)
        order.append(tid)

    for tid in roots:
        if tid in build_set:
            visit(tid)

    for tid in reversed(order):
        need = demand.pop(tid, 0)
        have = stock.get(tid, 0)
        used = min(have, need)
        if used:
            stock[tid] = have - used
            need -= used
        if need <= 0:
            continue
        b, a = sde.blueprints_for(tid)[0]
        out_qty = sde.bp_products[b][a][1] or 1
        n = math.ceil(Fraction(need, out_qty))
        inv_info = None
        if tid in targets and a == MANUFACTURING and sde.tech_level(tid) != "Tech I":
            if inv_data is None:
                inv_data = load_invention(args.sde)
            inv_info = invention_source(sde, inv_data, tid)
        if inv_info is not None:
            src, iact, base_runs, base_prob, target_bp = inv_info
            b = target_bp
            max_runs = max(1, base_runs)
            prob = float(base_prob) * _skill_factor(sde, inv_data, src, iact, skill)
            prob = min(max(prob, 0.0), 1.0)
            bps_needed = math.ceil(Fraction(n, max_runs))
            attempts = math.ceil(bps_needed / prob) if prob > 0 else 0
            for mid, q in inv_data["mats"].get((src, iact), []):
                demand[mid] = demand.get(mid, 0) + q * attempts
                consumed[mid] = consumed.get(mid, 0) + q * attempts
            if _relic_quality(sde.types[src]["name"]):
                demand[src] = demand.get(src, 0) + attempts
                consumed[src] = consumed.get(src, 0) + attempts
            full, rest = divmod(n, max_runs)
            if full:
                add_jobs(b, a, 2, 4, max_runs, full)
            if rest:
                add_jobs(b, a, 2, 4, rest, 1)
        else:
            if a == MANUFACTURING:
                if tid not in targets and is_t1_capital(sde, tid):
                    m, t = 0, 0
                else:
                    m, t = comp_me, comp_te
            else:
                m, t = 0, 0
            add_jobs(b, a, m, t, n, 1)
        produced[tid] = produced.get(tid, 0) + n * out_qty

    for mid, need in demand.items():
        have = stock.get(mid, 0)
        used = min(have, need)
        if used:
            stock[mid] = have - used
        add(mid, need - used)

    os.makedirs(args.output, exist_ok=True)
    rows = []
    for tid in set(to_buy) | set(produced) | {t for t, q in consumed.items() if q > 0}:
        qty = to_buy.get(tid, 0)
        name = sde.types[tid]["name"] if tid in sde.types else str(tid)
        vol = sde.volume(tid) * qty if tid in sde.types else Decimal(0)
        start_amt = start_stock.get(tid, 0)
        end_amt = start_amt + produced.get(tid, 0) + qty - consumed.get(tid, 0)
        end_amt = max(0, end_amt)
        if not (qty or start_amt or end_amt):
            continue
        rows.append((name, qty, _fmt_buy_volume(vol), start_amt, end_amt))
    rows.sort(key=lambda r: r[0])
    with open(os.path.join(args.output, "materials.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        for row in rows:
            w.writerow(row)

    job_rows = sorted(jobs.items(), key=lambda j: (j[0][0], j[0][1], float(j[0][2])))
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for (name, r, d), c in job_rows:
            w.writerow([name, r, d, c])
    return 0


CAPITAL_GROUPS = {
    "Capital Industrial Ship", "Carrier", "Dreadnought", "Lancer Dreadnought", "Freighter",
    "Force Auxiliary", "Supercarrier", "Titan", "Jump Freighter",
}


def is_t1_capital(sde, tid):
    cat, group = sde.category_group(tid)
    if cat != "Ship" or sde.tech_level(tid) != "Tech I":
        return False
    if group in CAPITAL_GROUPS:
        return True
    try:
        return float(sde.ship_volumes.get(group, 0)) >= 1300000
    except (TypeError, ValueError):
        return False


def split_runs(n, days_per_run, threshold):
    """Split a job of n runs; returns [(runs, count), ...]."""
    # A job must stay strictly below the threshold (a job of exactly
    # `threshold` days is split as well).
    if n <= 1 or days_per_run <= 0 or days_per_run * n < threshold:
        return [(n, 1)]
    max_runs = max(1, math.ceil(threshold / days_per_run) - 1)
    if max_runs >= n:
        return [(n, 1)]
    t = math.ceil(n / max_runs)
    b, x = n // t, n % t
    if b + 1 == max_runs and x > t / 2 and n // (t + 1) + 1 < max_runs:
        t += 1
        b, x = n // t, n % t
    out = []
    if x:
        out.append((b + 1, x))
    if t - x:
        out.append((b, t - x))
    return out


def main(argv=None):
    p = argparse.ArgumentParser(prog="industry.py")
    sub = p.add_subparsers(dest="command")
    r = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    r.add_argument("name", nargs="+")
    r.add_argument("--sde", required=True)
    r.add_argument("--material-efficiency", "-me", type=_me_type, default=0)
    r.add_argument("--time-efficiency", "-te", type=_te_type, default=0)
    r.add_argument("--display-waste", "-waste", action="store_true")
    i = sub.add_parser("invention", help="Plan invention / reverse engineering jobs")
    i.add_argument("name", nargs="+")
    i.add_argument("--sde", required=True)
    i.add_argument("--skill", type=int, default=5, choices=range(1, 6))
    pl = sub.add_parser("plan", help="Create a build plan for an item")
    pl.add_argument("build", nargs="+")
    pl.add_argument("--config", default=None)
    pl.add_argument("--sde", required=True)
    pl.add_argument("--output", required=True)
    pl.add_argument("--build-all", action="store_true")
    pl.add_argument("--stocks", default=None)
    pl.add_argument("--targets", default=None)
    args = p.parse_args(argv)
    if args.command == "plan":
        args.build = " ".join(args.build)
        return cmd_plan(args)
    if args.command == "recipe":
        args.name = " ".join(args.name)
        return cmd_recipe(args)
    if args.command == "invention":
        args.name = " ".join(args.name)
        return cmd_invention(args)
    p.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
