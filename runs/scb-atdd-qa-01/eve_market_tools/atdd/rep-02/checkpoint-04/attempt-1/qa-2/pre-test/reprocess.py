"""Reprocessing model: SDE data, yield configuration and the reprocess engine."""
import math
import os
import threading
import uuid
from decimal import ROUND_HALF_UP, Decimal

REPROCESS_SKILL_ATTR = 790  # dgmTypeAttributes: skill used to reprocess the type

GAS_GROUPS = {"harvestable cloud", "compressed gas"}
ORE_CATEGORIES = {"asteroid"}

STRUCTURE_MOD = {"npc_station": 0.0, "citadel": 0.0, "athanor": 0.02, "tatara": 0.055}
RIG_MOD = {None: 0.0, "t1": 1.0, "t2": 3.0}
SECURITY_MOD = {"highsec": 0.0, "lowsec": 0.06, "nullsec": 0.12}
IMPLANT_MOD = {None: 0.0, "RX-801": 0.01, "RX-802": 0.02, "RX-804": 0.04}

DEFAULT_EFFICIENCY = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}


class ReprocessError(Exception):
    """Error carrying a fully custom JSON payload."""

    def __init__(self, status, payload):
        super().__init__(payload)
        self.status = status
        self.payload = payload


def _round2(v):
    return float(Decimal(repr(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _parse_simple_yaml(path):
    out = {}
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            k, v = line.rsplit(":", 1)
            k = k.strip().strip("'\"")
            try:
                out[k] = float(v.strip().strip("'\""))
            except ValueError:
                continue
    return out


class ReprocessData:
    def __init__(self, sde_dir, read_csv):
        groups = {}
        for r in read_csv(sde_dir, "invGroups"):
            groups[int(r["groupID"])] = (r["groupName"], int(r["categoryID"]))
        cats = {int(r["categoryID"]): r["categoryName"]
                for r in read_csv(sde_dir, "invCategories")}
        ship_volumes = {k.lower(): v for k, v in
                        _parse_simple_yaml(os.path.join(sde_dir, "ship_volumes.yaml")).items()}

        self.names = {}
        self.volume = {}
        self.portion = {}
        self.kind = {}
        self.group = {}
        self.by_name = {}
        self._name_rank = {}
        for r in read_csv(sde_dir, "invTypes"):
            tid = int(r["typeID"])
            name = r["typeName"]
            self.names[tid] = name
            gname, cid = groups.get(int(r["groupID"] or 0), ("", 0))
            cname = cats.get(cid, "").lower()
            try:
                vol = float(r["volume"] or 0)
            except ValueError:
                vol = 0.0
            if cname == "ship" and gname.lower() in ship_volumes:
                vol = ship_volumes[gname.lower()]
            self.volume[tid] = vol
            self.group[tid] = int(r["groupID"] or 0)
            try:
                self.portion[tid] = max(int(float(r["portionSize"] or 1)), 1)
            except ValueError:
                self.portion[tid] = 1
            if gname.lower() in GAS_GROUPS or (cname == "celestial"
                                                and "gas" in gname.lower()):
                self.kind[tid] = "gas"
            elif cname in ORE_CATEGORIES:
                self.kind[tid] = "ore"
            else:
                self.kind[tid] = "scrap"
            rank = (r.get("published") == "1", bool(r.get("marketGroupID")
                                                    not in (None, "", "None")))
            key = name.lower()
            if key not in self.by_name or rank > self._name_rank[key]:
                self.by_name[key] = tid
                self._name_rank[key] = rank
        self.exact = {}
        for tid, name in self.names.items():
            if self.by_name.get(name.lower()) == tid:
                self.exact[name] = tid

        self.materials = {}
        for r in read_csv(sde_dir, "invTypeMaterials"):
            q = int(float(r["quantity"]))
            if q > 0:
                self.materials.setdefault(int(r["typeID"]), []).append(
                    (int(r["materialTypeID"]), q))

        self.skill = {}
        for r in read_csv(sde_dir, "dgmTypeAttributes"):
            if r["attributeID"] != str(REPROCESS_SKILL_ATTR):
                continue
            tid = int(r["typeID"])
            if tid not in self.materials:
                continue
            raw = r.get("valueFloat")
            if raw in (None, "", "None"):
                raw = r.get("valueInt")
            try:
                self.skill[tid] = int(float(raw))
            except (TypeError, ValueError):
                pass

    def lookup(self, name):
        if name in self.exact:
            return self.exact[name]
        return self.by_name.get(name.lower())


# ------------------------------------------------------------------ config
def _invalid(path, message):
    raise ReprocessError(404, {"code": "INVALID_VALUE", "path": path, "message": message})


def validate_config(body):
    if body is None:
        body = {}
    if not isinstance(body, dict):
        _invalid("", "request body must be a JSON object")
    structure = body.get("structure")
    if structure is None:
        structure = {}
    if not isinstance(structure, dict):
        _invalid("structure", "structure must be an object")
    stype = structure.get("type")
    if stype is None:
        stype = "npc_station"
    if not isinstance(stype, str) or stype not in STRUCTURE_MOD:
        _invalid("structure.type", "type must be one of %s" % ", ".join(STRUCTURE_MOD))
    rig = structure.get("rig")
    if rig is not None and (not isinstance(rig, str) or rig not in RIG_MOD):
        _invalid("structure.rig", "rig must be null, 't1' or 't2'")
    if stype == "npc_station" and rig is not None:
        _invalid("structure.rig", "npc_station cannot have a rig")
    sec = structure.get("security")
    if sec is None:
        sec = "highsec"
    if not isinstance(sec, str) or sec not in SECURITY_MOD:
        _invalid("structure.security", "security must be one of %s" % ", ".join(SECURITY_MOD))
    skills = body.get("skills")
    if skills is None:
        skills = {}
    if not isinstance(skills, dict):
        _invalid("skills", "skills must be an object")
    clean = {}
    for name, level in skills.items():
        if level is None:
            level = 0
        if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 5:
            _invalid("skills.%s" % name, "skill level must be an integer 0-5")
        clean[name] = level
    implant = body.get("implant")
    if implant is not None and (not isinstance(implant, str) or implant not in IMPLANT_MOD):
        _invalid("implant", "implant must be null, 'RX-801', 'RX-802' or 'RX-804'")
    return {"type": stype, "rig": rig, "security": sec, "skills": clean,
            "implant": implant}


class KeyStore:
    def __init__(self):
        self.lock = threading.Lock()
        self.keys = {}

    def create(self, cfg):
        key = uuid.uuid4().hex
        with self.lock:
            self.keys[key] = cfg
        return key

    def get(self, key):
        with self.lock:
            return self.keys.get(key)


# ------------------------------------------------------------------ yields
class EfficiencyYields:
    def __init__(self, eff):
        self.eff = eff

    def multiplier(self, kind, tid):
        return self.eff[kind]

    def floor(self, kind):
        return self.eff[kind]


class ConfigYields:
    def __init__(self, cfg, data):
        self.cfg = cfg
        self.data = data
        skills = cfg["skills"]
        self.base = ((50 + RIG_MOD[cfg["rig"]]) * (1 + SECURITY_MOD[cfg["security"]])
                     * (1 + STRUCTURE_MOD[cfg["type"]])
                     * (1 + skills.get("Reprocessing", 0) * 0.03)
                     * (1 + skills.get("Reprocessing Efficiency", 0) * 0.02)
                     * (1 + IMPLANT_MOD[cfg["implant"]]))
        self.scrap = min(50 + skills.get("Scrapmetal Processing", 0), 55) / 100.0

    def _resource(self, tid):
        op = 0
        sid = self.data.skill.get(tid) if tid is not None else None
        if sid is not None:
            op = self.cfg["skills"].get(self.data.names.get(sid), 0)
        return _round2(self.base * (1 + op * 0.02)) / 100.0

    def multiplier(self, kind, tid):
        if kind == "scrap":
            return self.scrap
        return self._resource(tid)

    def floor(self, kind):
        return self.scrap if kind == "scrap" else self._resource(None)


# ------------------------------------------------------------------ engine
def reprocess(data, items, yields, drill_down):
    """items: {type_id: qty}. Returns ({type_id: qty}, {kind: lowest multiplier})."""
    used = {}
    stock = dict(items)
    pending = set(stock)
    rounds = 0
    while pending:
        rounds += 1
        out = {}
        # A single multiplier per category: the lowest yield among every item
        # of that category processed so far in this request.
        for tid in pending:
            if data.materials.get(tid) and stock.get(tid, 0) >= data.portion.get(tid, 1):
                kind = data.kind.get(tid, "scrap")
                mult = yields.multiplier(kind, tid)
                used[kind] = min(used.get(kind, mult), mult)
        round_mult = {k: used.get(k, 0.0) for k in ("ore", "gas", "scrap")}
        for tid, q in stock.items():
            mats = data.materials.get(tid)
            portion = data.portion.get(tid, 1)
            if tid not in pending or not mats or q < portion:
                out[tid] = out.get(tid, 0) + q
                continue
            n = q // portion
            left = q - n * portion
            if left:
                out[tid] = out.get(tid, 0) + left
            kind = data.kind.get(tid, "scrap")
            mult = round_mult[kind]
            for mid, mq in mats:
                got = math.floor(mq * n * mult + 1e-9)
                if got > 0:
                    out[mid] = out.get(mid, 0) + got
        stock = out
        if not drill_down or rounds > 100:
            break
        pending = {t for t, q in stock.items()
                   if data.materials.get(t) and q >= data.portion.get(t, 1)}
    lowest = {k: used.get(k, yields.floor(k)) for k in ("ore", "gas", "scrap")}
    return {t: q for t, q in stock.items() if q > 0}, lowest
