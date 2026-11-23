#!/usr/bin/env python3
"""EVE Online industry planner CLI built on the Static Data Export (SDE)."""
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
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {"1": "Tech I", "2": "Tech II", "14": "Tech III"}
INVENTION = 8
REVERSE_ENGINEERING = 7
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)
DATACORE_GROUP = 333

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
RELIC_QUALITIES = [
    ("Intact", Fraction(26, 100), 20),
    ("Malfunctioning", Fraction(21, 100), 10),
    ("Wrecked", Fraction(14, 100), 3),
]
BASE_ME = 2
BASE_TE = 4


def read_csv(sde, name):
    path = os.path.join(sde, name)
    opener = bz2.open if name.endswith(".bz2") else open
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def none(v):
    return v is None or v == "" or v == "None"


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # type: ignore

        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        for k, v in data.items():
            result[str(k)] = Decimal(str(v))
        return result
    except ImportError:
        pass
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            key = key.strip().strip("'\"")
            val = val.strip().strip("'\"")
            try:
                result[key] = Decimal(val)
            except InvalidOperation:
                continue
    return result


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            if r.get("published") != "1":
                continue
            tid = int(r["typeID"])
            self.types[tid] = r
            self.name_to_id.setdefault(r["typeName"], tid)
        self.groups = {int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {
            int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")
        }
        self.market_groups = {
            int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_types = {
            int(r["typeID"]): r for r in read_csv(path, "invMetaTypes.csv.bz2")
        }

        # blueprint -> activity -> (product, qty)
        self.bp_products = {}
        # product -> list of (blueprint, activity)
        self.product_sources = {}
        # invented blueprint -> list of (source, activity, runs)
        self.invention_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            if bp not in self.types or prod not in self.types:
                continue
            if act in INVENTION_ACTIVITIES:
                self.invention_sources.setdefault(prod, []).append((bp, act, qty))
                continue
            if act not in ACTIVITY_NAMES:
                continue
            self.bp_products.setdefault(bp, {})[act] = (prod, qty)
            self.product_sources.setdefault(prod, []).append((bp, act))

        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.times[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            key = (int(r["typeID"]), int(r["activityID"]))
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), int(r["quantity"]))
            )

        self.ship_volumes = load_ship_volumes(path)

        self.probabilities = {}
        for r in read_csv(path, "industryActivityProbabilities.csv.bz2"):
            try:
                key = (int(r["typeID"]), int(r["activityID"]), int(r["productTypeID"]))
                self.probabilities[key] = Fraction(r["probability"])
            except (ValueError, KeyError, TypeError):
                continue

        self.skills = {}
        for r in read_csv(path, "industryActivitySkills.csv.bz2"):
            key = (int(r["typeID"]), int(r["activityID"]))
            self.skills.setdefault(key, []).append((int(r["skillID"]), int(r["level"])))

    def name(self, tid):
        t = self.types.get(tid)
        return t["typeName"] if t is not None else str(tid)

    def group_and_category(self, tid):
        t = self.types[tid]
        g = self.groups.get(int(t["groupID"]))
        if g is None:
            return "Unknown", "Unknown"
        c = self.categories.get(int(g["categoryID"]))
        return (c["categoryName"] if c else "Unknown"), g["groupName"]

    def market_path(self, tid):
        mg = self.types[tid].get("marketGroupID")
        if none(mg):
            return "None"
        parts = []
        cur = int(mg)
        seen = set()
        while cur in self.market_groups and cur not in seen:
            seen.add(cur)
            row = self.market_groups[cur]
            parts.append(row["marketGroupName"])
            parent = row.get("parentGroupID")
            if none(parent):
                break
            cur = int(parent)
        if not parts:
            return "None"
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mt = self.meta_types.get(tid)
        if mt is None:
            return "Tech I"
        return TECH_LEVELS.get(mt.get("metaGroupID"), "Tech I")

    def volume(self, tid):
        category, group = self.group_and_category(tid)
        if category == "Ship" and group in self.ship_volumes:
            return format_volume(self.ship_volumes[group])
        try:
            return format_volume(Decimal(self.types[tid]["volume"]))
        except (InvalidOperation, TypeError):
            return "0.00"

    def is_buildable(self, tid):
        return tid in self.product_sources

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity_id) for a product/blueprint name."""
        tid = self.name_to_id.get(name)
        if tid is None:
            return None
        if tid in self.bp_products:
            acts = self.bp_products[tid]
            act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
            return acts[act][0], tid, act
        sources = self.product_sources.get(tid)
        if not sources:
            return tid, None, None
        sources = sorted(sources, key=lambda s: (0 if s[1] == MANUFACTURING else 1, s[0]))
        bp, act = sources[0]
        return tid, bp, act


def format_pct(p):
    return f"{round(p * 100, 2):.2f}"


def relic_quality(name):
    for q, chance, runs in RELIC_QUALITIES:
        if name.startswith(q):
            return q, chance, runs
    return None


def cmd_invention(args):
    sde = SDE(args.sde)
    tid = sde.name_to_id.get(args.name)
    if tid is None:
        print(f"Error: unknown item '{args.name}'", file=sys.stderr)
        return 1
    # Resolve to product + its (invented) blueprint
    if tid in sde.bp_products and MANUFACTURING in sde.bp_products[tid]:
        bp = tid
        product = sde.bp_products[tid][MANUFACTURING][0]
    else:
        product = tid
        bps = sorted(b for b, a in sde.product_sources.get(tid, []) if a == MANUFACTURING)
        bps_inv = [b for b in bps if b in sde.invention_sources]
        if not bps_inv:
            print(f"Error: '{args.name}' cannot be invented", file=sys.stderr)
            return 1
        bp = bps_inv[0]
    sources = sorted(sde.invention_sources.get(bp, []), key=lambda s: s[0])
    if not sources:
        print(f"Error: '{args.name}' cannot be invented", file=sys.stderr)
        return 1

    tech = sde.tech_level(product)
    relic_sources = [s for s in sources if relic_quality(sde.name(s[0]))]
    is_t3 = tech == "Tech III" or (tech != "Tech II" and relic_sources and
                                   len(relic_sources) == len(sources))
    if is_t3:
        tech = "Tech III"
        order = {q: i for i, (q, _, _) in enumerate(RELIC_QUALITIES)}
        sources = sorted(relic_sources or sources, key=lambda s: (
            order.get((relic_quality(sde.name(s[0])) or ("",))[0], 99),
            sde.name(s[0]).lower(), s[0]))
    else:
        tech = "Tech II"
    first_src, first_act, _ = sources[0]

    category, group = sde.group_and_category(product)
    mats = {}
    for mid, mq in sde.materials.get((first_src, first_act), []):
        mats[mid] = mats.get(mid, 0) + mq
    datacores = [m for m in mats if m in sde.types and
                 int(sde.types[m]["groupID"]) == DATACORE_GROUP] or list(mats)
    datacore_names = sorted((sde.name(m) for m in datacores), key=lambda n: (n.lower(), n))
    per_run = mats[datacores[0]] if datacores else 0

    skill_ids = []
    for sid, _lvl in sde.skills.get((first_src, first_act), []):
        if sid not in skill_ids:
            skill_ids.append(sid)
    skill_names = sorted((sde.name(s) for s in skill_ids), key=lambda n: (n.lower(), n))
    n_enc = sum(1 for n in skill_names if "Encryption Methods" in n)
    n_sci = len(skill_names) - n_enc
    level = args.skill
    skill_factor = 1.0
    for _ in range(n_sci):
        skill_factor += level / 30
    for _ in range(n_enc):
        skill_factor += level / 40
    minutes = math.ceil(sde.times.get((first_src, first_act), 0) / 60)

    def calc(base, runs, dec):
        _, mult, druns, dme, dte = dec
        p = float(base) * skill_factor * (1 + mult / 100)
        p = max(0.0, min(1.0, p))
        return [format_pct(p), str(runs + druns), str(BASE_ME + dme), str(BASE_TE + dte)]

    decs = [DECRYPTORS[0]] + sorted(DECRYPTORS[1:], key=lambda d: (d[0].lower(), d[0]))
    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {sde.name(first_src)} ({first_src})")
    lines += [
        f"Datacores: {', '.join(datacore_names)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]
    if is_t3:
        lines.append("| Invented From                | Decryptor                       "
                     "| Probability | Runs | ME | TE |")
        lines.append("|------------------------------|---------------------------------"
                     "|-------------|------|----|----|")
        for src, act, _qty in sources:
            rname = sde.name(src)
            rq = relic_quality(rname)
            base = rq[1] if rq else sde.probabilities.get((src, act, bp), Fraction(0))
            runs = rq[2] if rq else _qty
            for dec in decs:
                pr, r, me, te = calc(base, runs, dec)
                lines.append(f"| {rname:<28} | {dec[0]:<32}| {pr:<11} | {r:<4} | {me:<2} | {te:<2} |")
    else:
        lines.append("| Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|---------------------------------|-------------|------|----|----|")
        base = sde.probabilities.get((first_src, first_act, bp), Fraction(0))
        runs = sources[0][2]
        for dec in decs:
            pr, r, me, te = calc(base, runs, dec)
            lines.append(f"| {dec[0]:<32}| {pr:<11} | {r:<4} | {me:<2} | {te:<2} |")
    print("\n".join(lines))
    return 0


def format_volume(d):
    d = Decimal(d)
    s = format(d.normalize(), "f") if d != 0 else "0"
    whole, _, frac = s.partition(".")
    frac = frac.rstrip("0").ljust(2, "0")
    return f"{whole}.{frac}"


def render_table(rows, waste=False):
    headers = ["Item", "Quantity", "Waste", "Buildable"] if waste else ["Item", "Quantity", "Buildable"]
    widths = [len(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))

    def line(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    sep = "|" + "|".join(":" + "-" * w + ":" for w in widths[:-1])
    sep += "|" + "-" * (widths[-1] + 1) + ":|"
    return [line(headers), sep] + [line(r) for r in rows]


def material_amount(per_run, me, runs=1):
    """ceil(max(1, per_run * (1 - ME/100) * runs)) using exact arithmetic."""
    return math.ceil(max(Fraction(1), Fraction(per_run) * (1 - Fraction(me, 100)) * runs))


def cmd_recipe(args):
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"Error: unknown item '{args.name}'", file=sys.stderr)
        return 1
    product, bp, act = resolved
    if bp is None:
        print(f"Error: '{args.name}' has no manufacturing or reaction recipe", file=sys.stderr)
        return 1

    category, group = sde.group_and_category(product)
    qty = sde.bp_products[bp][act][1]
    me = args.material_efficiency if act == MANUFACTURING else 0
    te = args.time_efficiency  # TE applies to all activities (ME is manufacturing-only)
    seconds = Fraction(sde.times.get((bp, act), 0)) * (1 - Fraction(te, 100))
    minutes = math.ceil(seconds / 60)

    mats = {}
    for mid, mq in sde.materials.get((bp, act), []):
        mats[mid] = mats.get(mid, 0) + mq
    rows = []
    for mid, mq in mats.items():
        if act == MANUFACTURING:
            amount = material_amount(mq, me)
            waste = amount - material_amount(mq, 10)
        else:
            amount, waste = mq, 0
        row = [sde.name(mid), str(amount)]
        if args.display_waste:
            row.append(str(waste))
        row.append("Yes" if sde.is_buildable(mid) else "No")
        rows.append(row)
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {sde.volume(product)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    lines.extend(render_table(rows, args.display_waste))
    print("\n".join(lines))
    return 0


def me_value(v):
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid ME '{v}': must be an integer in [0,10]")
    if not 0 <= n <= 10:
        raise argparse.ArgumentTypeError(f"invalid ME '{v}': must be an integer in [0,10]")
    return n


def te_value(v):
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid TE '{v}': must be an even integer in [0,20]")
    if not 0 <= n <= 20 or n % 2:
        raise argparse.ArgumentTypeError(f"invalid TE '{v}': must be an even integer in [0,20]")
    return n


def load_config(path):
    """Load a flat YAML mapping (PyYAML if available, otherwise a simple parser)."""
    try:
        import yaml  # type: ignore

        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return dict(data)
    except ImportError:
        pass
    data = {}
    parent = None
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            indented = line[0] in " \t"
            key, _, val = line.partition(":")
            key = key.strip().strip("'\"")
            val = val.strip().strip("'\"")
            if val == "":
                if not indented:
                    data[key] = {}
                    parent = key
                continue
            try:
                parsed = int(val)
            except ValueError:
                try:
                    parsed = float(val)
                except ValueError:
                    parsed = val
            if indented and parent is not None and isinstance(data.get(parent), dict):
                data[parent][key] = parsed
            else:
                parent = None
                data[key] = parsed
    return data


def _is_int(tok):
    return tok.isdigit()


DECRYPTOR_BY_NAME = {d[0].lower(): d for d in DECRYPTORS}


def parse_build_string(sde, text):
    """Parse a build string into a dict describing the requested build."""
    tokens = text.split()
    jobs = 1
    if tokens and len(tokens[-1]) > 1 and tokens[-1][0] in "xX" and _is_int(tokens[-1][1:]):
        jobs = int(tokens[-1][1:])
        tokens = tokens[:-1]
    for k in range(len(tokens), 0, -1):
        name = " ".join(tokens[:k])
        if name not in sde.name_to_id:
            continue
        rest = tokens[k:]
        res = {"name": name, "jobs": jobs, "me": 0, "te": 0, "runs": 1,
               "decryptor": None, "relic": None, "kind": "item"}
        if not rest:
            return res
        if not _is_int(rest[0]):
            continue
        res["runs"] = int(rest[0])
        rest = rest[1:]
        if not rest:
            return res
        if len(rest) == 2 and all(_is_int(t) for t in rest):
            res.update(kind="normal", me=int(rest[0]), te=int(rest[1]))
            return res
        joined = " ".join(rest).lower()
        if joined in DECRYPTOR_BY_NAME:
            res.update(kind="invention", decryptor=DECRYPTOR_BY_NAME[joined])
            return res
        for j in range(1, len(rest)):
            dname = " ".join(rest[:j]).lower()
            relic = " ".join(rest[j:])
            if dname in DECRYPTOR_BY_NAME and relic in sde.name_to_id:
                res.update(kind="reverse", decryptor=DECRYPTOR_BY_NAME[dname], relic=relic)
                return res
    return None


def type_volume(sde, tid):
    category, group = sde.group_and_category(tid)
    if category == "Ship" and group in sde.ship_volumes:
        return sde.ship_volumes[group]
    try:
        return Decimal(sde.types[tid]["volume"])
    except (InvalidOperation, TypeError, KeyError):
        return Decimal(0)


def format_float(d):
    d = Decimal(d)
    s = format(d.normalize(), "f") if d != 0 else "0"
    if "." not in s:
        s += ".0"
    return s


def invention_skill_factor(sde, src, act, level):
    names = []
    for sid, _lvl in sde.skills.get((src, act), []):
        n = sde.name(sid)
        if n not in names:
            names.append(n)
    factor = Fraction(1)
    for n in names:
        factor += Fraction(level, 40) if "Encryption Methods" in n else Fraction(level, 30)
    return factor


CAPITAL_GROUPS = {"Titan", "Supercarrier", "Dreadnought", "Lancer Dreadnought", "Carrier",
                  "Force Auxiliary", "Freighter", "Jump Freighter", "Capital Industrial Ship"}


def is_t1_capital(sde, tid):
    category, group = sde.group_and_category(tid)
    return category == "Ship" and group in CAPITAL_GROUPS and sde.tech_level(tid) == "Tech I"


def pick_source(sde, tid):
    sources = sorted(sde.product_sources[tid],
                     key=lambda s: (0 if s[1] == MANUFACTURING else 1, s[0]))
    return sources[0]


def component_order(sde, roots):
    """Buildable items reachable from roots, ordered so consumers precede producers."""
    post = []
    state = {}
    for root in roots:
        if root not in sde.product_sources or root in state:
            continue
        stack = [(root, False)]
        while stack:
            tid, done = stack.pop()
            if done:
                state[tid] = 2
                post.append(tid)
                continue
            if tid in state:
                continue
            state[tid] = 1
            stack.append((tid, True))
            bp_, act_ = pick_source(sde, tid)
            for mid, _q in sde.materials.get((bp_, act_), []):
                if mid in sde.product_sources and mid not in state:
                    stack.append((mid, False))
    return list(reversed(post))


def split_runs(n, days_per_run, split_days):
    """Split a job of n runs so no piece reaches the split_days threshold."""
    if n <= 1 or days_per_run <= 0 or n * days_per_run <= split_days:
        return [n]
    # Every piece may take at most split_days.
    max_runs = math.floor(Fraction(split_days) / Fraction(days_per_run))
    max_runs = max(1, max_runs)
    t = math.ceil(Fraction(n, max_runs))
    b, x = divmod(n, t)
    return [b + 1] * x + [b] * (t - x)


def parse_quantity(tok):
    tok = tok.replace(",", "").replace("_", "")
    return int(tok) if tok.isdigit() else None


def parse_stock_file(sde, path):
    """Parse lines of '{Item Name} {Quantity} [anything...]' into {type_id: qty}."""
    result = {}
    lower = {}
    for n, t in sde.name_to_id.items():
        lower.setdefault(n.lower(), t)
    with open(path, encoding="utf-8-sig") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            tokens = line.split()
            found = None
            for k in range(len(tokens) - 1, 0, -1):
                qty = parse_quantity(tokens[k])
                if qty is None:
                    continue
                name = " ".join(tokens[:k])
                tid = sde.name_to_id.get(name)
                if tid is None:
                    continue
                found = (tid, qty)
                break
            if found is None:
                for k in range(len(tokens) - 1, 0, -1):
                    qty = parse_quantity(tokens[k])
                    tid = lower.get(" ".join(tokens[:k]).lower())
                    if qty is not None and tid is not None:
                        found = (tid, qty)
                        break
            if found is None:
                # Fall back to the first quantity-looking token after a known name prefix.
                print(f"Warning: {path}:{lineno}: could not parse line '{line}'",
                      file=sys.stderr)
                continue
            result[found[0]] = result.get(found[0], 0) + found[1]
    return result


def target_invention(sde, bp, skill):
    """Invention parameters with no decryptor: (src, act, max_runs, prob, is_relic)."""
    sources = sorted(sde.invention_sources.get(bp, []), key=lambda s: s[0])
    if not sources:
        return None
    relics = [s for s in sources if relic_quality(sde.name(s[0]))]
    if relics and len(relics) == len(sources):
        order = {q: i for i, (q, _, _) in enumerate(RELIC_QUALITIES)}
        relics.sort(key=lambda s: (order.get(relic_quality(sde.name(s[0]))[0], 99),
                                   sde.name(s[0]).lower(), s[0]))
        src, act, _r = relics[0]
        rq = relic_quality(sde.name(src))
        base, max_runs, is_relic = rq[1], rq[2], True
    else:
        src, act, max_runs = sources[0]
        base = sde.probabilities.get((src, act, bp), Fraction(0))
        is_relic = False
    prob = base * invention_skill_factor(sde, src, act, skill)
    prob = max(Fraction(0), min(Fraction(1), prob))
    if prob <= 0:
        return None
    return src, act, max(1, max_runs), prob, is_relic


def cmd_plan(args):
    try:
        config = load_config(args.config)
    except Exception as exc:  # noqa: BLE001
        print(f"Error: could not read config '{args.config}': {exc}", file=sys.stderr)
        return 1
    if not isinstance(config, dict):
        print("Error: config must be a mapping", file=sys.stderr)
        return 1

    def _int_in(key, default, lo, hi):
        val = config.get(key, default)
        if isinstance(val, bool) or not isinstance(val, int):
            if isinstance(val, float) and val.is_integer():
                val = int(val)
            else:
                raise ValueError(f"'{key}' must be an integer in [{lo},{hi}], got {val!r}")
        if not lo <= val <= hi:
            raise ValueError(f"'{key}' must be an integer in [{lo},{hi}], got {val!r}")
        return val

    try:
        te_bonus = Fraction(_int_in("te_bonus", 0, 0, 30)) / 100
        skill = _int_in("invention_skill", 5, 1, 5)
        split_days = config.get("split_days", 3.0)
        if split_days is None:
            split_days = 3.0
        if isinstance(split_days, bool) or not isinstance(split_days, (int, float)) \
                or not 0 < split_days <= 30:
            raise ValueError(f"'split_days' must be a number in (0,30], got {split_days!r}")
        split_days = Fraction(str(min(30.0, float(split_days))))
        comp = config.get("component_bpo_defaults") or {}
        if not isinstance(comp, dict):
            raise ValueError("'component_bpo_defaults' must be a mapping")
        saved = config
        config = comp
        try:
            comp_me = _int_in("me", 10, 0, 10)
            comp_te = _int_in("te", 20, 0, 20)
        finally:
            config = saved
    except ValueError as exc:
        print(f"Error: invalid config: {exc}", file=sys.stderr)
        return 1

    sde = SDE(args.sde)

    try:
        stocks = parse_stock_file(sde, args.stocks) if args.stocks else {}
        targets = parse_stock_file(sde, args.targets) if args.targets else {}
    except OSError as exc:
        print(f"Error: could not read stock file: {exc}", file=sys.stderr)
        return 1

    build = parse_build_string(sde, args.build)
    if build is None:
        print(f"Error: could not parse build string '{args.build}'", file=sys.stderr)
        return 1
    product, bp, act = sde.resolve(build["name"])
    if bp is None:
        print(f"Error: '{build['name']}' cannot be built", file=sys.stderr)
        return 1

    runs, njobs = build["runs"], build["jobs"]
    me, te = build["me"], build["te"]
    buy = {}

    consumed = {}

    def add(tid, qty):
        buy[tid] = buy.get(tid, 0) + qty
        consumed[tid] = consumed.get(tid, 0) + qty

    job_runs = [runs] * njobs
    if build["kind"] in ("invention", "reverse"):
        if act != MANUFACTURING or not sde.invention_sources.get(bp):
            print(f"Error: '{build['name']}' cannot be invented", file=sys.stderr)
            return 1
        sources = sorted(sde.invention_sources[bp], key=lambda s: s[0])
        dec = build["decryptor"]
        if build["kind"] == "reverse":
            rid = sde.name_to_id[build["relic"]]
            match = [s for s in sources if s[0] == rid]
            if not match:
                print(f"Error: '{build['relic']}' cannot produce '{build['name']}'",
                      file=sys.stderr)
                return 1
            src, sact, base_runs = match[0]
            rq = relic_quality(build["relic"])
            base = rq[1] if rq else sde.probabilities.get((src, sact, bp), Fraction(0))
            if rq:
                base_runs = rq[2]
        else:
            src, sact, base_runs = sources[0]
            base = sde.probabilities.get((src, sact, bp), Fraction(0))
        _, mult, druns, dme, dte = dec
        max_runs = max(1, base_runs + druns)
        me, te = BASE_ME + dme, BASE_TE + dte
        prob = base * invention_skill_factor(sde, src, sact, skill) * (1 + Fraction(mult, 100))
        prob = max(Fraction(0), min(Fraction(1), prob))
        if prob <= 0:
            print("Error: invention probability is zero", file=sys.stderr)
            return 1
        # Jobs cannot exceed the invented blueprint's max runs: split them.
        job_runs = []
        for _ in range(njobs):
            left = runs
            while left > 0:
                job_runs.append(min(left, max_runs))
                left -= max_runs
        successes = math.ceil(Fraction(sum(job_runs), max_runs))
        attempts = math.ceil(successes / prob)
        for mid, mq in sde.materials.get((src, sact), []):
            add(mid, mq * attempts)
        if build["kind"] == "reverse":
            add(src, attempts)
        if dec[0] != "None":
            did = sde.name_to_id.get(dec[0])
            if did is not None:
                add(did, attempts)

    if act != MANUFACTURING:
        me = 0
    base_time = Fraction(sde.times.get((bp, act), 0))
    mats = {}
    for mid, mq in sde.materials.get((bp, act), []):
        mats[mid] = mats.get(mid, 0) + mq
    jobs = {}

    def run_jobs(bp_id, mats_, me_, te_, runs_list):
        per_run = Fraction(sde.times.get((bp_id, act_of[bp_id]), 0)) \
            * (1 - Fraction(te_, 100)) * (1 - te_bonus)
        if args.build_all:
            runs_list = [p for r in runs_list for p in split_runs(r, per_run / 86400, split_days)]
        for r in runs_list:
            for mid, mq in mats_.items():
                add(mid, math.ceil(max(Fraction(r), Fraction(mq) * r * (1 - Fraction(me_, 100)))))
            rounded = round(float(per_run * r / 86400), 2)
            days = str(rounded) if args.build_all else f"{rounded:.2f}"
            key = (sde.name(bp_id), r, days)
            jobs[key] = jobs.get(key, 0) + 1

    act_of = {bp: act}
    run_jobs(bp, mats, me, te, job_runs)

    produced = {}
    stock_left = dict(stocks)
    targets_set = set()
    for tid, tq in targets.items():
        if tq > 0:
            buy[tid] = buy.get(tid, 0) + tq
            targets_set.add(tid)
    if product in targets_set:
        # The main build's output counts toward maintaining its own stock target.
        main_out = sum(job_runs) * sde.bp_products[bp][act][1]
        stock_left[product] = stock_left.get(product, 0) + main_out
        produced[product] = produced.get(product, 0) + main_out

    order = component_order(sde, list(buy))
    for tid in order:
        if not args.build_all and tid not in targets_set:
            continue
        total = buy.get(tid, 0)
        if total <= 0:
            continue
        have = stock_left.get(tid, 0)
        used = min(have, total)
        stock_left[tid] = have - used
        need = total - used
        buy.pop(tid, None)
        if need <= 0:
            continue
        cbp, cact = pick_source(sde, tid)
        qty = sde.bp_products[cbp][cact][1]
        nruns = math.ceil(Fraction(need, qty))
        produced[tid] = produced.get(tid, 0) + nruns * qty
        cmats = {}
        for mid, mq in sde.materials.get((cbp, cact), []):
            cmats[mid] = cmats.get(mid, 0) + mq
        act_of[cbp] = cact
        if tid in targets_set and cact == MANUFACTURING and sde.invention_sources.get(cbp):
            inv = target_invention(sde, cbp, skill)
            if inv is not None:
                isrc, isact, imax, iprob, irelic = inv
                runs_list = []
                left = nruns
                while left > 0:
                    runs_list.append(min(left, imax))
                    left -= imax
                attempts = math.ceil(len(runs_list) / iprob)
                for mid, mq in sde.materials.get((isrc, isact), []):
                    add(mid, mq * attempts)
                if irelic:
                    add(isrc, attempts)
                run_jobs(cbp, cmats, BASE_ME, BASE_TE, runs_list)
                continue
        if cact == MANUFACTURING:
            cme, cte = (0, 0) if is_t1_capital(sde, tid) else (comp_me, comp_te)
        else:
            cme, cte = 0, 0
        run_jobs(cbp, cmats, cme, cte, [nruns])

    os.makedirs(args.output, exist_ok=True)
    with open(os.path.join(args.output, "materials.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        rows = []
        for tid in set(buy) | set(produced) | set(consumed):
            start = stocks.get(tid, 0)
            to_buy = 0
            if tid in buy:
                have = stock_left.get(tid, 0)
                to_buy = max(0, buy[tid] - have)
            used = consumed.get(tid, 0)
            made = produced.get(tid, 0)
            if used <= 0 and made <= 0 and to_buy <= 0:
                continue
            end = start + made + to_buy - used
            if to_buy <= 0 and start <= 0 and end <= 0:
                continue
            rows.append((sde.name(tid), tid, to_buy, start, end))
        for name, tid, qty, start, end in sorted(rows):
            w.writerow([name, qty, format_float(type_volume(sde, tid) * qty), start, end])
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        rows = [(n, r, c, d) for (n, r, d), c in jobs.items()]
        rows.sort(key=lambda x: (x[0], x[1], x[2], float(x[3])))
        for n, r, c, d in rows:
            w.writerow([n, r, d, c])
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint typeName")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--material-efficiency", "-me", type=me_value, default=0,
                   help="Material efficiency, integer in [0,10]")
    p.add_argument("--time-efficiency", "-te", type=te_value, default=0,
                   help="Time efficiency, even integer in [0,20]")
    p.add_argument("--display-waste", "-waste", action="store_true",
                   help="Display waste due to ME not being max")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", nargs="+", help="Exact product or blueprint typeName")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--skill", type=int, default=5, choices=range(1, 6),
                   help="Level for all relevant skills (1-5)")
    p = sub.add_parser("plan", help="Create a build plan")
    p.add_argument("build", nargs="+", help="Build string")
    p.add_argument("--config", required=True, help="YAML build config file")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--output", required=True, help="Output directory")
    p.add_argument("--build-all", action="store_true",
                   help="Also build every buildable component in the tree")
    p.add_argument("--stocks", default=None, help="Text file of items currently on hand")
    p.add_argument("--targets", default=None, help="Text file of stock levels to maintain")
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
