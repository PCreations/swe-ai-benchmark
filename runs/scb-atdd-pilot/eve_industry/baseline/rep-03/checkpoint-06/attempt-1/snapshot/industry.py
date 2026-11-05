#!/usr/bin/env python3
"""EVE Online industry helper: recipe reports from the Static Data Export."""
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
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENT_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)

csv.field_size_limit(sys.maxsize)


def read_csv(sde, name):
    path = os.path.join(sde, name)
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


def to_int(v):
    if v is None or v == "" or v == "None":
        return None
    try:
        return int(v)
    except ValueError:
        return int(float(v))


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # optional

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): Decimal(str(v)) for k, v in data.items()}
    except ImportError:
        pass
    with open(path, "r", encoding="utf-8") as fh:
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
        self.name_to_ids = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = int(r["typeID"])
            t = {
                "typeID": tid,
                "groupID": to_int(r["groupID"]),
                "name": r["typeName"],
                "volume": r["volume"],
                "published": r["published"].strip() in ("1", "True", "true"),
                "marketGroupID": to_int(r["marketGroupID"]),
            }
            self.types[tid] = t
            self.name_to_ids.setdefault(t["name"], []).append(tid)

        self.groups = {}
        for r in read_csv(path, "invGroups.csv.bz2"):
            self.groups[int(r["groupID"])] = (int(r["categoryID"]), r["groupName"])
        self.categories = {}
        for r in read_csv(path, "invCategories.csv.bz2"):
            self.categories[int(r["categoryID"])] = r["categoryName"]
        self.market_groups = {}
        for r in read_csv(path, "invMarketGroups.csv.bz2"):
            self.market_groups[int(r["marketGroupID"])] = (
                to_int(r["parentGroupID"]),
                r["marketGroupName"],
            )
        self.meta_groups = {}
        for r in read_csv(path, "invMetaGroups.csv.bz2"):
            self.meta_groups[int(r["metaGroupID"])] = r["metaGroupName"]
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta_types[int(r["typeID"])] = to_int(r["metaGroupID"])

        # blueprint -> {activity: [(product, qty)]}
        self.products = {}
        # product -> [(blueprint, activity)]
        self.producers = {}
        # invented blueprint -> [(source type, activity, runs)]
        self.invent_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act in INVENT_ACTIVITIES:
                src, bpc, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
                self.invent_sources.setdefault(bpc, []).append((src, act, qty))
                continue
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            self.products.setdefault(bp, {}).setdefault(act, []).append((prod, qty))
            self.producers.setdefault(prod, []).append((bp, act))

        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            act = int(r["activityID"])
            if act in BUILD_ACTIVITIES or act in INVENT_ACTIVITIES:
                self.times[(int(r["typeID"]), act)] = int(r["time"])

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act in BUILD_ACTIVITIES or act in INVENT_ACTIVITIES:
                self.materials.setdefault((int(r["typeID"]), act), []).append(
                    (int(r["materialTypeID"]), int(r["quantity"]))
                )

        self.ship_volumes = load_ship_volumes(path)

    # ---- helpers -------------------------------------------------------
    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def find_type(self, name):
        ids = self.name_to_ids.get(name, [])
        pub = [i for i in ids if self.is_published(i)]
        return sorted(pub)[0] if pub else None

    def producers_of(self, product):
        """Published blueprints producing `product`, sorted deterministically."""
        cands = [
            (bp, act)
            for bp, act in self.producers.get(product, [])
            if self.is_published(bp)
        ]
        cands.sort(key=lambda x: (x[1] != MANUFACTURING, x[0]))
        return cands

    def is_buildable(self, tid):
        return bool(self.producers_of(tid))

    def resolve(self, name):
        """Return (blueprintID, activityID, productID, quantity) or raise."""
        tid = self.find_type(name)
        if tid is None:
            raise LookupError("Unknown or unpublished item: %r" % name)
        if tid in self.products:
            acts = self.products[tid]
            act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
            prods = sorted(acts[act], key=lambda x: (not self.is_published(x[0]), x[0]))
            prod, qty = prods[0]
            return tid, act, prod, qty
        cands = self.producers_of(tid)
        if not cands:
            raise LookupError("No recipe found for %r" % name)
        bp, act = cands[0]
        qty = next(q for p, q in self.products[bp][act] if p == tid)
        return bp, act, tid, qty

    def category_group(self, tid):
        gid = self.types[tid]["groupID"]
        cat_id, gname = self.groups.get(gid, (None, "Unknown"))
        return self.categories.get(cat_id, "Unknown"), gname

    def market_path(self, tid):
        mg = self.types[tid]["marketGroupID"]
        if mg is None or mg not in self.market_groups:
            return "None"
        parts, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            parent, name = self.market_groups[mg]
            parts.append(name)
            mg = parent
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg, "") if mg is not None else ""
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        if name == "Structure Tech II":
            return "Tech II"
        return "Tech I"

    def volume_str(self, tid):
        cat, gname = self.category_group(tid)
        if cat == "Ship" and gname in self.ship_volumes:
            return "%.2f" % self.ship_volumes[gname]
        try:
            v = Decimal(self.types[tid]["volume"])
        except (InvalidOperation, TypeError):
            v = Decimal(0)
        s = format(v.normalize(), "f")
        if "." not in s:
            s += ".00"
        else:
            whole, frac = s.split(".")
            if len(frac) < 2:
                s = whole + "." + frac.ljust(2, "0")
        return s


def material_amount(qty, me, runs=1):
    """ceil(max(1, qty * (1 - ME/100) * runs)) computed exactly."""
    return math.ceil(max(Fraction(1), Fraction(qty) * Fraction(100 - me, 100) * runs))


def _int_in_range(lo, hi, even=False):
    def conv(v):
        try:
            n = int(v)
        except ValueError:
            raise argparse.ArgumentTypeError("invalid integer: %r" % v)
        if n < lo or n > hi:
            raise argparse.ArgumentTypeError("must be in range [%d,%d]" % (lo, hi))
        if even and n % 2:
            raise argparse.ArgumentTypeError("must be an even integer")
        return n
    return conv


def cmd_recipe(args):
    sde = SDE(args.sde)
    try:
        bp, act, prod, qty = sde.resolve(args.name)
    except LookupError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    item = sde.types[prod]
    cat, gname = sde.category_group(prod)
    seconds = sde.times.get((bp, act), 0)
    te = getattr(args, "time_efficiency", 0) or 0
    me = getattr(args, "material_efficiency", 0) or 0
    if act != MANUFACTURING:
        me = 0
    minutes = math.ceil(Fraction(seconds) * Fraction(100 - te, 100) / 60)
    rows = []
    for mid, mqty in sde.materials.get((bp, act), []):
        mname = sde.types[mid]["name"] if mid in sde.types else str(mid)
        need = material_amount(mqty, me, 1)
        best = material_amount(mqty, 10, 1) if act == MANUFACTURING else need
        rows.append((mname, need, "Yes" if sde.is_buildable(mid) else "No", need - best))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    out = [
        "ITEM: %s (%d)" % (item["name"], prod),
        "Group: %s > %s" % (cat, gname),
        "Market Group: %s" % sde.market_path(prod),
        "Tech Level: %s" % sde.tech_level(prod),
        "Volume: %s" % sde.volume_str(prod),
        "",
        "Recipe:",
        "Activity: %s" % ACTIVITY_NAMES[act],
        "Output Quantity: %d" % qty,
        "Run Time: %d" % minutes,
    ]
    waste = getattr(args, "display_waste", False)
    if waste:
        out += ["| Item | Quantity | Waste | Buildable |", "|:-:|:---:|:---:|---:|"]
    else:
        out += ["| Item | Quantity | Buildable |", "|:-:|:---:|---:|"]
    for name, q, b, w in rows:
        if waste:
            out.append("| %s | %d | %d | %s |" % (name, q, w, b))
        else:
            out.append("| %s | %d | %s |" % (name, q, b))
    print("\n".join(out))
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
RELICS = [
    # quality, base chance, base runs
    ("Intact", 0.26, 20),
    ("Malfunctioning", 0.21, 10),
    ("Wrecked", 0.14, 3),
]
BASE_ME, BASE_TE = 2, 4


def relic_quality(name):
    words = name.split()
    for i, (q, _, _) in enumerate(RELICS):
        if q in words:
            return i
    return None


def fmt_pct(p):
    """Format a 0-1 probability as a percentage with two decimals."""
    return "%.2f" % (p * 100)


def load_invention_extras(sde):
    probs, skills = {}, {}
    try:
        for r in read_csv(sde.path, "industryActivityProbabilities.csv.bz2"):
            act = int(r["activityID"])
            if act in INVENT_ACTIVITIES:
                probs[(int(r["typeID"]), act, int(r["productTypeID"]))] = float(
                    r["probability"]
                )
    except FileNotFoundError:
        pass
    for r in read_csv(sde.path, "industryActivitySkills.csv.bz2"):
        act = int(r["activityID"])
        if act in INVENT_ACTIVITIES:
            skills.setdefault((int(r["typeID"]), act), []).append(
                (int(r["skillID"]), to_int(r["level"]) or 0)
            )
    return probs, skills


def resolve_invention(sde, name):
    """Return (productID, inventedBlueprintID) or raise LookupError."""
    tid = sde.find_type(name)
    if tid is None:
        raise LookupError("Unknown or unpublished item: %r" % name)
    if tid in sde.invent_sources or MANUFACTURING in sde.products.get(tid, {}):
        prods = sde.products.get(tid, {}).get(MANUFACTURING, [])
        if not prods or tid not in sde.invent_sources:
            raise LookupError("No invention found for %r" % name)
        prods = sorted(prods, key=lambda x: (not sde.is_published(x[0]), x[0]))
        return prods[0][0], tid
    cands = [
        bp
        for bp, act in sde.producers_of(tid)
        if act == MANUFACTURING and bp in sde.invent_sources
    ]
    if not cands:
        cands = [bp for bp, act in sde.producers.get(tid, []) if bp in sde.invent_sources]
    if not cands:
        raise LookupError("No invention found for %r" % name)
    return tid, sorted(cands)[0]


def cmd_invention(args):
    sde = SDE(args.sde)
    try:
        prod, bpc = resolve_invention(sde, args.name)
    except LookupError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    probs, skills_map = load_invention_extras(sde)
    sources = sde.invent_sources[bpc]
    pub = [s for s in sources if sde.is_published(s[0])]
    sources = sorted(pub or sources, key=lambda s: (s[1] != INVENTION, s[0]))

    tech = sde.tech_level(prod)
    if tech not in ("Tech II", "Tech III"):
        is_relic = all(relic_quality(sde.types[s[0]]["name"]) is not None for s in sources)
        tech = "Tech III" if is_relic else "Tech II"
    is_t3 = tech == "Tech III"
    if not is_t3:
        sources = sources[:1]

    first_src, first_act, _ = sources[0]
    key = (first_src, first_act)
    tname = lambda i: sde.types[i]["name"] if i in sde.types else str(i)
    mats = sde.materials.get(key, [])
    datacores = sorted({tname(m) for m, _ in mats}, key=lambda n: (n.lower(), n))
    per_run = mats[0][1] if mats else 0
    req_skills = skills_map.get(key, [])
    skill_names = sorted({tname(s) for s, _ in req_skills}, key=lambda n: (n.lower(), n))
    n_science = sum(1 for s, _ in req_skills if "Encryption" not in tname(s))
    n_encrypt = len(req_skills) - n_science
    lvl = args.skill
    # Sum each science skill's contribution individually (matches reference floats).
    skill_mult = 1.0
    for _ in range(n_science):
        skill_mult += lvl / 30
    if n_encrypt:
        skill_mult += lvl / 40
    minutes = math.ceil(sde.times.get(key, 0) / 60)

    def row_vals(base, base_runs, dec):
        dname, dprob, druns, dme, dte = dec
        p = float(base) * skill_mult * (1 + dprob / 100)
        p = max(0.0, min(1.0, p))
        return [dname, fmt_pct(p), str(base_runs + druns), str(BASE_ME + dme), str(BASE_TE + dte)]

    decs = [DECRYPTORS[0]] + sorted(DECRYPTORS[1:], key=lambda d: d[0].lower())
    rows = []
    if is_t3:
        srcs = []
        for src, act, runs in sources:
            q = relic_quality(tname(src))
            srcs.append((q if q is not None else len(RELICS), tname(src).lower(), src, act, runs))
        srcs.sort()
        for q, _, src, act, runs in srcs:
            if q < len(RELICS):
                base, base_runs = RELICS[q][1], RELICS[q][2]
            else:
                base, base_runs = probs.get((src, act, bpc), 0.0), runs
            for d in decs:
                rows.append([tname(src)] + row_vals(base, base_runs, d))
        widths = [29, 32, 12, 5, 3, 3]
        header = ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"]
    else:
        src, act, runs = sources[0]
        base = probs.get((src, act, bpc), 0.0)
        for d in decs:
            rows.append(row_vals(base, runs, d))
        widths = [32, 12, 5, 3, 3]
        header = ["Decryptor", "Probability", "Runs", "ME", "TE"]

    def line(cells):
        return "|" + "|".join(" " + c.ljust(w) for c, w in zip(cells, widths)) + "|"

    cat, gname = sde.category_group(prod)
    out = [
        "ITEM: %s (%d)" % (tname(prod), prod),
        "Group: %s > %s" % (cat, gname),
        "Market Group: %s" % sde.market_path(prod),
        "Tech Level: %s" % tech,
        "",
        "Invention:",
    ]
    if not is_t3:
        out.append("Base: %s (%d)" % (tname(first_src), first_src))
    out += [
        "Datacores: %s" % ", ".join(datacores),
        "Required Per Run: %d" % per_run,
        "Skills: %s" % ", ".join(skill_names),
        "Time: %d" % minutes,
        "Probabilities:",
        line(header),
        "|" + "|".join("-" * (w + 1) for w in widths) + "|",
    ]
    out += [line(r) for r in rows]
    print("\n".join(out))
    return 0


# ---------------------------------------------------------------------------
# plan command
# ---------------------------------------------------------------------------
def load_simple_yaml(path):
    try:
        import yaml  # optional

        with open(path, "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except ImportError:
        pass
    data = {}
    stack = [(-1, data)]
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            indent = len(line) - len(line.lstrip())
            key, _, val = line.strip().partition(":")
            key = key.strip().strip("'\"")
            val = val.strip().strip("'\"")
            while len(stack) > 1 and stack[-1][0] >= indent:
                stack.pop()
            cur = stack[-1][1]
            if val == "":
                child = {}
                cur[key] = child
                stack.append((indent, child))
                continue
            try:
                cur[key] = int(val)
            except ValueError:
                try:
                    cur[key] = float(val)
                except ValueError:
                    cur[key] = val
    return data


def _is_int(tok):
    try:
        int(tok)
        return True
    except ValueError:
        return False


def parse_build_string(s):
    """Return dict describing the build request."""
    tokens = s.split()
    if not tokens:
        raise ValueError("Empty build string")
    jobs = 1
    last = tokens[-1]
    if len(tokens) > 1 and last[:1] in ("x", "X") and _is_int(last[1:]):
        jobs = int(last[1:])
        tokens = tokens[:-1]
    if not tokens:
        raise ValueError("Missing item name")
    res = {"jobs": jobs, "kind": "item", "runs": 1, "me": 0, "te": 0,
           "decryptor": None, "relic": None}
    if _is_int(tokens[-1]):
        if len(tokens) >= 4 and all(_is_int(t) for t in tokens[-3:]):
            res.update(kind="normal", name=" ".join(tokens[:-3]), runs=int(tokens[-3]),
                       me=int(tokens[-2]), te=int(tokens[-1]))
        else:
            res.update(name=" ".join(tokens[:-1]), runs=int(tokens[-1]))
        return res
    idx = None
    for i in range(len(tokens) - 1, 0, -1):
        if _is_int(tokens[i]):
            idx = i
            break
    if idx is not None:
        rest = " ".join(tokens[idx + 1:])
        dec_names = sorted((d[0] for d in DECRYPTORS), key=len, reverse=True)
        for dn in dec_names:
            if rest.lower() == dn.lower():
                res.update(kind="invention", name=" ".join(tokens[:idx]),
                           runs=int(tokens[idx]), decryptor=dn)
                return res
            if rest.lower().startswith(dn.lower() + " "):
                res.update(kind="reverse", name=" ".join(tokens[:idx]),
                           runs=int(tokens[idx]), decryptor=dn,
                           relic=rest[len(dn) + 1:].strip())
                return res
    res["name"] = " ".join(tokens)
    return res


def invention_skill_mult(sde, skills_map, key, lvl):
    req = skills_map.get(key, [])
    tname = lambda i: sde.types[i]["name"] if i in sde.types else str(i)
    n_science = sum(1 for s, _ in req if "Encryption" not in tname(s))
    n_encrypt = len(req) - n_science
    mult = 1.0
    for _ in range(n_science):
        mult += lvl / 30
    if n_encrypt:
        mult += lvl / 40
    return mult


def build_amount(qty, me, runs):
    """EVE material formula: max(runs, ceil(qty * runs * (1 - ME/100)))."""
    return max(runs, math.ceil(Fraction(qty) * Fraction(100 - me, 100) * runs))


def fmt_volume(v):
    s = format(v.normalize(), "f") if v != 0 else "0"
    if "." not in s:
        s += ".0"
    return s


def plan_request(sde, req, config, top=None):
    """Return (materials {typeID: qty}, jobs [(name, runs, days, count)])."""
    te_bonus = int(config.get("te_bonus", 0) or 0)
    skill = int(config.get("invention_skill", 5) or 5)
    buy = {}

    def add(tid, q):
        buy[tid] = buy.get(tid, 0) + q

    runs, njobs = req["runs"], req["jobs"]
    total_runs = runs * njobs
    if req["kind"] in ("invention", "reverse"):
        prod, bpc = resolve_invention(sde, req["name"])
        bp, act = bpc, MANUFACTURING
        probs, skills_map = load_invention_extras(sde)
        dec = next(d for d in DECRYPTORS if d[0].lower() == req["decryptor"].lower())
        sources = sde.invent_sources[bpc]
        pub = [s for s in sources if sde.is_published(s[0])]
        sources = sorted(pub or sources, key=lambda s: (s[1] != INVENTION, s[0]))
        if req["kind"] == "reverse":
            rid = sde.find_type(req["relic"])
            match = [s for s in sources if s[0] == rid]
            if not match:
                raise LookupError("Relic %r cannot reverse engineer %r"
                                  % (req["relic"], req["name"]))
            src, iact, base_runs = match[0]
            q = relic_quality(req["relic"])
            if q is not None:
                base, base_runs = RELICS[q][1], RELICS[q][2]
            else:
                base = probs.get((src, iact, bpc), 0.0)
        else:
            src, iact, base_runs = sources[0]
            base = probs.get((src, iact, bpc), 0.0)
        key = (src, iact)
        mult = invention_skill_mult(sde, skills_map, key, skill)
        p = float(base) * mult * (1 + dec[1] / 100)
        p = max(0.0, min(1.0, p))
        if p <= 0:
            raise LookupError("Invention probability is zero")
        bpc_runs = base_runs + dec[2]
        me, te = BASE_ME + dec[3], BASE_TE + dec[4]
        bpcs = math.ceil(Fraction(total_runs, bpc_runs))
        attempts = math.ceil(Fraction(bpcs) / Fraction(p))
        for mid, mq in sde.materials.get(key, []):
            add(mid, mq * attempts)
        if dec[0] != "None":
            did = sde.find_type(dec[0])
            if did is not None:
                add(did, attempts)
        if req["kind"] == "reverse":
            add(src, attempts)
    else:
        bp, act, prod, _ = sde.resolve(req["name"])
        me, te = req["me"], req["te"]
    if act != MANUFACTURING:
        me = 0
    for mid, mq in sde.materials.get((bp, act), []):
        add(mid, build_amount(mq, me, runs) * njobs)
    seconds = Fraction(sde.times.get((bp, act), 0))
    secs = seconds * Fraction(100 - te, 100) * Fraction(100 - te_bonus, 100) * runs
    days = round(float(secs / 86400), 2)
    jobs = [(sde.types[bp]["name"], runs, days, njobs)]
    if top is not None:
        top.update(bp=bp, act=act, prod=prod, me=me, te=te, runs=runs, njobs=njobs)
    return buy, jobs


def split_runs(n, days_per_run, split_days):
    """Split a job of `n` runs; return list of (runs, count)."""
    if n <= 1 or days_per_run <= 0 or not (days_per_run * n > split_days):
        return [(n, 1)]
    max_runs = math.floor(split_days / days_per_run)
    if max_runs < 1:
        max_runs = 1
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


def parse_stock_file(sde, path):
    """Parse lines of `{Item Name} {Quantity} [anything...]` into {typeID: qty}."""
    result = {}
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            tokens = line.split()

            def qty_of(tok):
                t = tok.replace(",", "").replace("_", "")
                try:
                    return int(t)
                except ValueError:
                    try:
                        f = float(t)
                    except ValueError:
                        return None
                    return int(f) if f == int(f) else None

            found = None
            first_num = None
            for i in range(1, len(tokens)):
                q = qty_of(tokens[i])
                if q is None:
                    continue
                if first_num is None:
                    first_num = (i, q)
                tid = sde.find_type(" ".join(tokens[:i]))
                if tid is not None:
                    found = (tid, q)
                    break
            if found is None:
                if first_num is None:
                    raise ValueError("%s:%d: expected '{Item Name} {Quantity}'"
                                     % (path, lineno))
                raise LookupError("%s:%d: unknown item %r"
                                  % (path, lineno, " ".join(tokens[:first_num[0]])))
            tid, q = found
            result[tid] = result.get(tid, 0) + q
    return result


def invention_params(sde, bpc, skill, decryptor="None", relic=None):
    """Return dict with invention key, probability, bpc runs, ME/TE and source."""
    probs, skills_map = load_invention_extras(sde)
    dec = next(d for d in DECRYPTORS if d[0].lower() == decryptor.lower())
    sources = sde.invent_sources[bpc]
    pub = [s for s in sources if sde.is_published(s[0])]
    sources = sorted(pub or sources, key=lambda s: (s[1] != INVENTION, s[0]))
    if relic is None and all(s[1] == REVERSE_ENGINEERING for s in sources):
        # Pick the best-quality relic available.
        def qkey(s):
            q = relic_quality(sde.types[s[0]]["name"]) if s[0] in sde.types else None
            return (q if q is not None else len(RELICS), s[0])
        relic_src = sorted(sources, key=qkey)[0]
        relic = sde.types[relic_src[0]]["name"]
    if relic is not None:
        rid = sde.find_type(relic)
        match = [s for s in sources if s[0] == rid]
        if not match:
            raise LookupError("Relic %r cannot reverse engineer blueprint %d" % (relic, bpc))
        src, iact, base_runs = match[0]
        q = relic_quality(relic)
        if q is not None:
            base, base_runs = RELICS[q][1], RELICS[q][2]
        else:
            base = probs.get((src, iact, bpc), 0.0)
    else:
        src, iact, base_runs = sources[0]
        base = probs.get((src, iact, bpc), 0.0)
    key = (src, iact)
    mult = invention_skill_mult(sde, skills_map, key, skill)
    p = float(base) * mult * (1 + dec[1] / 100)
    p = max(0.0, min(1.0, p))
    if p <= 0:
        raise LookupError("Invention probability is zero")
    return {
        "key": key, "p": p, "bpc_runs": base_runs + dec[2],
        "me": BASE_ME + dec[3], "te": BASE_TE + dec[4], "src": src,
        "reverse": iact == REVERSE_ENGINEERING, "decryptor": dec[0],
    }


CAPITAL_VOLUME = Decimal(1300000)


def is_t1_capital(sde, tid):
    cat, gname = sde.category_group(tid)
    if cat != "Ship" or sde.tech_level(tid) != "Tech I":
        return False
    vol = sde.ship_volumes.get(gname)
    return vol is not None and vol >= CAPITAL_VOLUME


def _cfg_num(config, key, default, conv=float):
    v = config.get(key, default) if isinstance(config, dict) else default
    if v is None or v == "":
        return default
    try:
        return conv(v)
    except (TypeError, ValueError):
        return default


def plan_build_all(sde, req, config):
    """Plan building every buildable item in the tree.

    Returns (buy {tid: qty}, leftovers {tid: qty}, jobs [(name, runs, days, count)]).
    """
    te_bonus = _cfg_num(config, "te_bonus", 0, int)
    split_days = min(30.0, _cfg_num(config, "split_days", 3.0, float))
    comp = config.get("component_bpo_defaults") or {}
    if not isinstance(comp, dict):
        comp = {}
    comp_me = _cfg_num(comp, "me", 10, int)
    comp_te = _cfg_num(comp, "te", 20, int)

    top = {}
    inv_buy, _ = plan_request(sde, req, config, top)
    # Keep only the invention inputs (datacores, decryptors, relics).
    top_mats = {}
    for mid, mq in sde.materials.get((top["bp"], top["act"]), []):
        top_mats[mid] = top_mats.get(mid, 0) + build_amount(mq, top["me"], top["runs"]) * top["njobs"]
    for mid, q in top_mats.items():
        inv_buy[mid] = inv_buy.get(mid, 0) - q
        if inv_buy[mid] <= 0:
            del inv_buy[mid]

    buy = dict(inv_buy)
    demand = {}
    job_counts = {}

    def days_of(bp, act, te, runs):
        seconds = Fraction(sde.times.get((bp, act), 0))
        secs = seconds * Fraction(100 - te, 100) * Fraction(100 - te_bonus, 100) * runs
        return round(float(secs / 86400), 2)

    def per_run_days(bp, act, te):
        t = sde.times.get((bp, act), 0)
        return t / 3600 * (1 - te / 100) * (1 - te_bonus / 100) / 24

    def run_jobs(bp, act, me, te, total_runs_list):
        """total_runs_list: list of (runs, count) of unsplit jobs."""
        dpr = per_run_days(bp, act, te)
        name = sde.types[bp]["name"]
        for runs, cnt in total_runs_list:
            for jr, jc in split_runs(runs, dpr, split_days):
                key = (name, jr, days_of(bp, act, te, jr))
                job_counts[key] = job_counts.get(key, 0) + jc * cnt
                for mid, mq in sde.materials.get((bp, act), []):
                    q = build_amount(mq, me, jr) * jc * cnt
                    if sde.is_buildable(mid):
                        demand[mid] = demand.get(mid, 0) + q
                    else:
                        buy[mid] = buy.get(mid, 0) + q

    def recipe(tid):
        bp, act = sde.producers_of(tid)[0]
        qty = next(q for p, q in sde.products[bp][act] if p == tid)
        return bp, act, qty

    # Topological order of buildable components (parents before children).
    order, state = [], {}

    def visit(bp, act):
        for mid, _ in sde.materials.get((bp, act), []):
            if not sde.is_buildable(mid) or state.get(mid) == 2:
                continue
            if state.get(mid) == 1:
                continue  # cycle guard
            state[mid] = 1
            cbp, cact, _ = recipe(mid)
            visit(cbp, cact)
            state[mid] = 2
            order.append(mid)

    visit(top["bp"], top["act"])
    order.reverse()

    run_jobs(top["bp"], top["act"], top["me"], top["te"], [(top["runs"], top["njobs"])])
    leftovers = {}
    for tid in order:
        need = demand.get(tid, 0)
        if need <= 0:
            continue
        bp, act, qty = recipe(tid)
        total = math.ceil(Fraction(need, qty))
        leftovers[tid] = total * qty - need
        if act != MANUFACTURING:
            me, te = 0, 0
        elif is_t1_capital(sde, tid):
            me, te = 0, 0
        else:
            me, te = comp_me, comp_te
        run_jobs(bp, act, me, te, [(total, 1)])
    jobs = [(n, r, d, c) for (n, r, d), c in job_counts.items()]
    return buy, leftovers, jobs


def plan_with_stock(sde, req, config, stocks, targets, build_all):
    """Plan with a starting stockpile and stock targets.

    Returns (rows [(tid, to_buy, start, end)], jobs [(name, runs, days, count)]).
    """
    te_bonus = _cfg_num(config, "te_bonus", 0, int)
    split_days = min(30.0, _cfg_num(config, "split_days", 3.0, float))
    skill = _cfg_num(config, "invention_skill", 5, int) or 5
    comp = config.get("component_bpo_defaults") or {}
    if not isinstance(comp, dict):
        comp = {}
    comp_me = _cfg_num(comp, "me", 10, int)
    comp_te = _cfg_num(comp, "te", 20, int)

    top = {}
    inv_buy, _ = plan_request(sde, req, config, top)
    # Keep only the invention inputs (datacores, decryptors, relics).
    for mid, mq in sde.materials.get((top["bp"], top["act"]), []):
        inv_buy[mid] = inv_buy.get(mid, 0) - build_amount(mq, top["me"], top["runs"]) * top["njobs"]
    consumed = {m: q for m, q in inv_buy.items() if q > 0}  # raw (bought) consumption
    demand = {}      # buildable consumption
    produced = {}
    job_counts = {}

    def days_of(bp, act, te, runs):
        seconds = Fraction(sde.times.get((bp, act), 0))
        secs = seconds * Fraction(100 - te, 100) * Fraction(100 - te_bonus, 100) * runs
        return round(float(secs / 86400), 2)

    def per_run_days(bp, act, te):
        t = sde.times.get((bp, act), 0)
        return t / 3600 * (1 - te / 100) * (1 - te_bonus / 100) / 24

    def will_build(mid):
        return build_all and sde.is_buildable(mid)

    def run_jobs(bp, act, me, te, total_runs_list, split=True):
        dpr = per_run_days(bp, act, te)
        name = sde.types[bp]["name"]
        for runs, cnt in total_runs_list:
            if runs <= 0 or cnt <= 0:
                continue
            parts = split_runs(runs, dpr, split_days) if split else [(runs, 1)]
            for jr, jc in parts:
                key = (name, jr, days_of(bp, act, te, jr))
                job_counts[key] = job_counts.get(key, 0) + jc * cnt
                for mid, mq in sde.materials.get((bp, act), []):
                    q = build_amount(mq, me, jr) * jc * cnt
                    if will_build(mid):
                        demand[mid] = demand.get(mid, 0) + q
                    else:
                        consumed[mid] = consumed.get(mid, 0) + q

    def recipe(tid):
        bp, act = sde.producers_of(tid)[0]
        qty = next(q for p, q in sde.products[bp][act] if p == tid)
        return bp, act, qty

    order, state = [], {}

    def visit(bp, act):
        for mid, _ in sde.materials.get((bp, act), []):
            if build_all:
                visit_item(mid)

    def visit_item(tid):
        if not sde.is_buildable(tid) or state.get(tid):
            return
        state[tid] = 1
        cbp, cact, _ = recipe(tid)
        visit(cbp, cact)
        state[tid] = 2
        order.append(tid)

    visit(top["bp"], top["act"])
    for tid in sorted(targets):
        visit_item(tid)
    order.reverse()

    run_jobs(top["bp"], top["act"], top["me"], top["te"],
             [(top["runs"], top["njobs"])], split=build_all)
    for tid in order:
        need = demand.get(tid, 0) + targets.get(tid, 0) - stocks.get(tid, 0)
        if need <= 0:
            continue
        bp, act, qty = recipe(tid)
        total = math.ceil(Fraction(need, qty))
        produced[tid] = total * qty
        if tid in targets and bp in sde.invent_sources and act == MANUFACTURING:
            inv = invention_params(sde, bp, skill)
            bpc_runs = max(1, inv["bpc_runs"])
            full, rem = divmod(total, bpc_runs)
            bpcs = full + (1 if rem else 0)
            attempts = math.ceil(Fraction(bpcs) / Fraction(inv["p"]))
            for mid, mq in sde.materials.get(inv["key"], []):
                consumed[mid] = consumed.get(mid, 0) + mq * attempts
            if inv["reverse"]:
                consumed[inv["src"]] = consumed.get(inv["src"], 0) + attempts
            run_jobs(bp, act, inv["me"], inv["te"], [(bpc_runs, full), (rem, 1)],
                     split=build_all)
            continue
        if act != MANUFACTURING or is_t1_capital(sde, tid):
            me, te = 0, 0
        else:
            me, te = comp_me, comp_te
        run_jobs(bp, act, me, te, [(total, 1)], split=build_all)

    rows = []
    for tid in set(consumed) | set(demand) | set(produced) | set(targets):
        start = stocks.get(tid, 0)
        used = consumed.get(tid, 0) + demand.get(tid, 0)
        made = produced.get(tid, 0)
        bought = 0
        if not (tid in demand or tid in produced):
            bought = max(0, used + targets.get(tid, 0) - start - made)
        if used <= 0 and made <= 0 and bought <= 0:
            continue
        end = start + made + bought - used
        if bought <= 0 and start <= 0 and end <= 0:
            continue
        rows.append((tid, bought, start, end))
    jobs = [(n, r, d, c) for (n, r, d), c in job_counts.items()]
    return rows, jobs


def cmd_plan(args):
    sde = SDE(args.sde)
    config = load_simple_yaml(args.config) if args.config else {}
    leftovers = {}
    stock_rows = None
    try:
        req = parse_build_string(args.build)
        if getattr(args, "stocks", None) or getattr(args, "targets", None):
            stocks = parse_stock_file(sde, args.stocks) if args.stocks else {}
            targets = parse_stock_file(sde, args.targets) if args.targets else {}
            stock_rows, jobs = plan_with_stock(sde, req, config, stocks, targets,
                                               getattr(args, "build_all", False))
            buy = {}
        elif getattr(args, "build_all", False):
            buy, leftovers, jobs = plan_build_all(sde, req, config)
        else:
            buy, jobs = plan_request(sde, req, config)
    except (LookupError, ValueError, OSError) as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    os.makedirs(args.output, exist_ok=True)
    rows = []
    for tid, q, start, end in stock_rows or []:
        try:
            vol = Decimal(sde.types[tid]["volume"])
        except (InvalidOperation, TypeError):
            vol = Decimal(0)
        rows.append((sde.types[tid]["name"], q, fmt_volume(vol * q), start, end))
    for tid in set(buy) | set(leftovers):
        q = buy.get(tid, 0)
        end = leftovers.get(tid, 0)
        if leftovers and q <= 0 and end <= 0:
            continue
        try:
            vol = Decimal(sde.types[tid]["volume"])
        except (InvalidOperation, TypeError):
            vol = Decimal(0)
        rows.append((sde.types[tid]["name"], q, fmt_volume(vol * q), 0, end))
    rows.sort(key=lambda r: r[0])
    with open(os.path.join(args.output, "materials.csv"), "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "to_buy", "buy_volume", "start_amount", "end_amount"])
        w.writerows(rows)
    jobs.sort(key=lambda j: (j[0], j[1], j[3], j[2]))
    with open(os.path.join(args.output, "jobs.csv"), "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["name", "runs", "days", "count"])
        for name, runs, days, count in jobs:
            w.writerow([name, runs, str(days), count])
    return 0


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "plan":
        p = argparse.ArgumentParser(prog="industry.py plan")
        p.add_argument("build", nargs="+", help="Build string")
        p.add_argument("--config", required=True, help="YAML build config")
        p.add_argument("--sde", required=True, help="Path to SDE directory")
        p.add_argument("--output", required=True, help="Output directory")
        p.add_argument("--build-all", dest="build_all", action="store_true",
                       help="Build all buildable components in the tree")
        p.add_argument("--stocks", default=None, help="Stockpile file")
        p.add_argument("--targets", default=None, help="Stock targets file")
        args = p.parse_args(argv[1:])
        args.build = " ".join(args.build)
        return cmd_plan(args)
    parser = argparse.ArgumentParser(description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--material-efficiency", "-me", dest="material_efficiency",
                   type=_int_in_range(0, 10), default=0,
                   help="Material efficiency (0-10, default 0)")
    p.add_argument("--time-efficiency", "-te", dest="time_efficiency",
                   type=_int_in_range(0, 20, even=True), default=0,
                   help="Time efficiency (even, 0-20, default 0)")
    p.add_argument("--display-waste", "-waste", dest="display_waste",
                   action="store_true", help="Display waste due to non-max ME")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--skill", type=int, default=5, choices=range(1, 6),
                   help="Level for all relevant skills (1-5, default 5)")
    args = parser.parse_args(argv)
    if args.command not in ("recipe", "invention"):
        parser.print_help()
        return 2
    args.name = " ".join(args.name)
    if args.command == "invention":
        return cmd_invention(args)
    return cmd_recipe(args)


if __name__ == "__main__":
    sys.exit(main())
