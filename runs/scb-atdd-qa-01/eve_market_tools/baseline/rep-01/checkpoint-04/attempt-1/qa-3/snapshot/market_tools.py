#!/usr/bin/env python3
"""Market tooling API server (stdlib only)."""
import argparse
import bz2
import csv
import gzip
import io
import json
import os
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

csv.field_size_limit(sys.maxsize)

PRICE_COLUMNS = [
    "order_id", "duration", "is_buy_order", "issued", "location_id",
    "min_volume", "price", "range", "system_id", "type_id",
    "volume_remain", "volume_total",
]
STATION_COLUMNS = ["location_id", "type", "name"]

HUBS = [
    ("jita", "Jita IV - Moon 4 - Caldari Navy Assembly Plant"),
    ("amarr", "Amarr VIII (Oris) - Emperor Family Academy"),
    ("dodixie", "Dodixie IX - Moon 20 - Federation Navy Assembly Plant"),
    ("rens", "Rens VI - Moon 8 - Brutor Tribe Treasury"),
    ("hek", "Hek VIII - Moon 12 - Boundless Creation Factory"),
]
HUB_FALLBACK_IDS = {
    "jita": 60003760, "amarr": 60008494, "dodixie": 60011866,
    "rens": 60004588, "hek": 60005686,
}


class ApiError(Exception):
    def __init__(self, status, error, details):
        super().__init__(details)
        self.status = status
        self.error = error
        self.details = details


# --------------------------------------------------------------------------
# SDE
# --------------------------------------------------------------------------
class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}          # type_id -> name
        self.type_by_name = {}   # lower name -> type_id
        self.regions = {}        # region_id -> name
        self.systems = {}        # system_id -> (name, region_id)
        self.system_by_name = {}  # lower name -> system_id
        self.stations = {}       # station_id -> (name, system_id, region_id)
        self.station_by_name = {}
        self.type_info = {}      # type_id -> (group_id, volume, portion)
        self.groups = {}         # group_id -> (category_id, name)
        self.materials = {}      # type_id -> [(material_id, qty)]
        self.proc_skill = {}     # type_id -> skill type id
        self.ship_volumes = {}   # group name -> packaged volume
        self._load()

    def _read(self, name):
        p = os.path.join(self.path, name)
        if os.path.exists(p + ".bz2"):
            f = bz2.open(p + ".bz2", "rt", encoding="utf-8", newline="")
        elif os.path.exists(p):
            f = open(p, "r", encoding="utf-8", newline="")
        else:
            return []
        with f:
            return list(csv.DictReader(f))

    def _load(self):
        for r in self._read("invTypes.csv"):
            try:
                tid = int(r["typeID"])
            except (ValueError, KeyError):
                continue
            self.types[tid] = r["typeName"]
            self.type_by_name.setdefault(r["typeName"].lower(), tid)
            self.type_info[tid] = (_int(r.get("groupID")), _float(r.get("volume")),
                                   max(_int(r.get("portionSize")) or 1, 1))
        for r in self._read("invGroups.csv"):
            try:
                self.groups[int(r["groupID"])] = (_int(r.get("categoryID")),
                                                  r.get("groupName", ""))
            except (ValueError, KeyError):
                continue
        for r in self._read("invTypeMaterials.csv"):
            try:
                self.materials.setdefault(int(r["typeID"]), []).append(
                    (int(r["materialTypeID"]), int(r["quantity"])))
            except (ValueError, KeyError):
                continue
        p = os.path.join(self.path, "dgmTypeAttributes.csv.bz2")
        if os.path.exists(p) or os.path.exists(p[:-4]):
            f = (bz2.open(p, "rt", encoding="utf-8", newline="")
                 if os.path.exists(p)
                 else open(p[:-4], "r", encoding="utf-8", newline=""))
            with f:
                rd = csv.reader(f)
                hdr = next(rd, None) or []
                try:
                    it, ia = hdr.index("typeID"), hdr.index("attributeID")
                    ivi, ivf = hdr.index("valueInt"), hdr.index("valueFloat")
                except ValueError:
                    it = None
                if it is not None:
                    for row in rd:
                        if len(row) > ia and row[ia] == "790":
                            v = _int(row[ivi])
                            if v is None:
                                v = _int(_float(row[ivf]))
                            if v is not None:
                                self.proc_skill[int(row[it])] = v
        yp = os.path.join(self.path, "ship_volumes.yaml")
        if os.path.exists(yp):
            with open(yp, encoding="utf-8") as f:
                for line in f:
                    line = line.split("#", 1)[0].strip()
                    if ":" not in line:
                        continue
                    k, v = line.rsplit(":", 1)
                    try:
                        self.ship_volumes[k.strip().strip("'\"")] = float(v.strip())
                    except ValueError:
                        pass
        for r in self._read("mapRegions.csv"):
            self.regions[int(r["regionID"])] = r["regionName"]
        for r in self._read("mapSolarSystems.csv"):
            sid = int(r["solarSystemID"])
            self.systems[sid] = (r["solarSystemName"], int(r["regionID"]))
            self.system_by_name[r["solarSystemName"].lower()] = sid
        for r in self._read("staStations.csv"):
            sid = int(r["stationID"])
            self.stations[sid] = (r["stationName"], int(r["solarSystemID"]),
                                  int(r["regionID"]))
            self.station_by_name[r["stationName"]] = sid
        self.jumps = {}
        for r in self._read("mapSolarSystemJumps.csv"):
            try:
                a, b = int(r["fromSolarSystemID"]), int(r["toSolarSystemID"])
            except (ValueError, KeyError):
                continue
            self.jumps.setdefault(a, set()).add(b)
            self.jumps.setdefault(b, set()).add(a)


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return None


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------------------------------
# Parsing helpers
# --------------------------------------------------------------------------
def parse_bool(v):
    s = str(v).strip().lower()
    if s in ("true", "1", "t", "yes", "y"):
        return True
    if s in ("false", "0", "f", "no", "n"):
        return False
    raise ValueError("invalid boolean %r" % v)


def parse_int(v):
    s = str(v).strip()
    try:
        return int(s)
    except ValueError:
        f = float(s)
        if f != int(f):
            raise ValueError("invalid integer %r" % v)
        return int(f)


def parse_dt(v):
    s = str(v).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def read_gz_csv(body, required):
    if not body:
        raise ApiError(400, "INVALID_FORMAT", "Empty request body")
    try:
        raw = gzip.decompress(body)
    except Exception as e:  # noqa
        raise ApiError(400, "INVALID_FORMAT",
                       "Failed to decompress gzip payload: %s" % e)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ApiError(400, "INVALID_FORMAT", "Payload is not valid UTF-8: %s" % e)
    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        header = next(reader, None)
        if header is None:
            raise ApiError(400, "INVALID_FORMAT", "CSV payload has no header")
        header = [h.strip() for h in header]
        missing = [c for c in required if c not in header]
        if missing:
            raise ApiError(400, "INVALID_FORMAT",
                           "Missing required columns: %s" % ", ".join(missing))
        idx = {c: header.index(c) for c in required}
        rows = []
        for lineno, row in enumerate(reader, start=2):
            if not row or all(not c.strip() for c in row):
                continue
            if len(row) != len(header):
                raise ApiError(400, "INVALID_FORMAT",
                               "Row %d has %d fields, expected %d"
                               % (lineno, len(row), len(header)))
            rows.append((lineno, {c: row[i] for c, i in idx.items()}))
        return rows
    except csv.Error as e:
        raise ApiError(400, "INVALID_FORMAT", "CSV parse error: %s" % e)


# --------------------------------------------------------------------------
# Market statistics helpers
# --------------------------------------------------------------------------
# Order tuple layout
O_ID, O_BUY, O_ISSUED, O_LOC, O_PRICE, O_SYS, O_TYPE, O_VOL, O_RANGE = range(9)


def split_filter(orders):
    """Return (buys, sells, buy_threshold, sell_threshold) after outlier filtering."""
    buys = [o for o in orders if o[O_BUY]]
    sells = [o for o in orders if not o[O_BUY]]
    bt = st = None
    if buys:
        bt = max(o[O_PRICE] for o in buys) * 0.1
        buys = [o for o in buys if o[O_PRICE] >= bt]
    if sells:
        st = min(o[O_PRICE] for o in sells) * 10.0
        sells = [o for o in sells if o[O_PRICE] <= st]
    return buys, sells, bt, st


def filter_by_type(orders):
    """Group orders by type, apply outlier filters per type, return filtered list."""
    by_type = {}
    for o in orders:
        by_type.setdefault(o[O_TYPE], []).append(o)
    out = []
    for lst in by_type.values():
        b, s, _, _ = split_filter(lst)
        out.extend(b)
        out.extend(s)
    return out


def pct5(orders, is_buy):
    if not orders:
        return None
    srt = sorted(orders, key=lambda o: o[O_PRICE], reverse=is_buy)
    total = sum(o[O_VOL] for o in srt)
    if total <= 0:
        return srt[0][O_PRICE]
    target = total * 0.05
    acc = 0.0
    val = 0.0
    for o in srt:
        take = min(o[O_VOL], target - acc)
        if take <= 0:
            break
        acc += take
        val += take * o[O_PRICE]
        if acc >= target:
            break
    if acc <= 0:
        return srt[0][O_PRICE]
    return val / acc


def r2(v):
    return None if v is None else round(v, 2)


def billions(v):
    return round(v / 1e9, 2)


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
class State:
    def __init__(self, sde):
        self.sde = sde
        self.lock = threading.RLock()
        self.books = {}      # market -> {order_id: order tuple}
        self.stations = {}   # location_id -> (type, name)
        self._all_cache = None
        self.effective_ts = None
        self.history = {}    # (region_id, type_id) -> {date: (average, volume)}
        self.hist_dates = set()

    def invalidate(self):
        self._all_cache = None

    def all_orders(self):
        with self.lock:
            if self._all_cache is None:
                merged = {}
                for book in self.books.values():
                    for oid, o in book.items():
                        prev = merged.get(oid)
                        if prev is None or o[O_ISSUED] >= prev[O_ISSUED]:
                            merged[oid] = o
                self._all_cache = list(merged.values())
            return self._all_cache

    def station_name(self, loc):
        if loc in self.stations:
            return self.stations[loc][1]
        if loc in self.sde.stations:
            return self.sde.stations[loc][0]
        return str(loc)

    def hub_location(self, hub_name, key):
        sid = self.sde.station_by_name.get(hub_name)
        if sid is None:
            for loc, (_, nm) in self.stations.items():
                if nm == hub_name:
                    return loc
            return HUB_FALLBACK_IDS[key]
        return sid

    def region_of_order(self, o):
        sysinfo = self.sde.systems.get(o[O_SYS])
        if sysinfo is not None:
            return sysinfo[1]
        st = self.sde.stations.get(o[O_LOC])
        if st is not None:
            return st[2]
        return None

    # ---------------- ingestion ----------------
    def ingest_prices(self, body, market, mode, location_id):
        rows = read_gz_csv(body, PRICE_COLUMNS)
        orders = []
        eff_ts = None
        for lineno, r in rows:
            try:
                o = (
                    parse_int(r["order_id"]),
                    parse_bool(r["is_buy_order"]),
                    parse_dt(r["issued"]),
                    parse_int(r["location_id"]),
                    float(r["price"]),
                    parse_int(r["system_id"]),
                    parse_int(r["type_id"]),
                    parse_int(r["volume_remain"]),
                    str(r["range"]).strip().lower(),
                )
                parse_int(r["duration"])
                parse_int(r["min_volume"])
                parse_int(r["volume_total"])
            except (ValueError, TypeError) as e:
                raise ApiError(400, "INVALID_FORMAT",
                               "Invalid value on row %d: %s" % (lineno, e))
            if eff_ts is None or o[O_ISSUED] > eff_ts:
                eff_ts = o[O_ISSUED]
            if location_id is not None and o[O_LOC] != location_id:
                continue
            orders.append(o)
        with self.lock:
            if eff_ts is not None:
                self.effective_ts = eff_ts
            # The newest snapshot of a station supersedes older snapshots of
            # the same station that were uploaded under other markets.
            new_locs = {o[O_LOC] for o in orders}
            if new_locs:
                for mk, bk in self.books.items():
                    if mk == market:
                        continue
                    stale = [oid for oid, o in bk.items() if o[O_LOC] in new_locs]
                    for oid in stale:
                        del bk[oid]
            if mode == "replace":
                book = {}
                for o in orders:
                    prev = book.get(o[O_ID])
                    if prev is None or o[O_ISSUED] >= prev[O_ISSUED]:
                        book[o[O_ID]] = o
                self.books[market] = book
            else:
                book = self.books.setdefault(market, {})
                for o in orders:
                    prev = book.get(o[O_ID])
                    if prev is None or o[O_ISSUED] >= prev[O_ISSUED]:
                        book[o[O_ID]] = o
            self.invalidate()
        return len(orders)

    def ingest_stations(self, body):
        rows = read_gz_csv(body, STATION_COLUMNS)
        parsed = []
        for lineno, r in rows:
            try:
                loc = parse_int(r["location_id"])
            except ValueError as e:
                raise ApiError(400, "INVALID_FORMAT",
                               "Invalid value on row %d: %s" % (lineno, e))
            typ = r["type"].strip()
            if typ not in ("Structure", "Station"):
                raise ApiError(400, "INVALID_FORMAT",
                               "Invalid station type on row %d: %r" % (lineno, typ))
            parsed.append((loc, typ, r["name"]))
        with self.lock:
            for loc, typ, name in parsed:
                self.stations[loc] = (typ, name)
        return len(parsed)

    # ---------------- queries ----------------
    def _resolve_region(self, region_raw):
        try:
            rid = int(region_raw)
        except ValueError:
            rid = None
            for k, v in self.sde.regions.items():
                if v.lower() == str(region_raw).lower():
                    rid = k
        if rid is None or rid not in self.sde.regions:
            raise ApiError(404, "UNKNOWN_ITEMS",
                           "Unknown region: %s" % region_raw)
        return rid

    def _resolve_type(self, raw):
        raw = str(raw).strip()
        try:
            tid = int(raw)
        except ValueError:
            tid = self.sde.type_by_name.get(raw.lower())
        if tid is None or tid not in self.sde.types:
            return None
        return tid

    def region_orders(self, rid):
        return [o for o in self.all_orders() if self.region_of_order(o) == rid]

    def market_region(self, region_raw, params):
        rid = self._resolve_region(region_raw)
        type_ids = None
        if "type_ids" in params:
            raw = ",".join(params["type_ids"])
            items = [x.strip() for x in raw.split(",") if x.strip()]
            type_ids = []
            unknown = []
            for it in items:
                tid = self._resolve_type(it)
                if tid is None:
                    unknown.append(it)
                else:
                    type_ids.append(tid)
            if unknown:
                raise ApiError(404, "UNKNOWN_ITEMS",
                               "Unknown type ids: %s" % ", ".join(unknown))
        hubs_n = None
        if "hubs" in params:
            try:
                hubs_n = int(params["hubs"][-1])
            except ValueError:
                raise ApiError(400, "INVALID_FORMAT", "hubs must be an integer")

        orders = self.region_orders(rid)
        filtered = filter_by_type(orders)
        sells = [o for o in filtered if not o[O_BUY]]
        buys = [o for o in filtered if o[O_BUY]]
        result = {
            "name": self.sde.regions[rid],
            "sell_orders": len(sells),
            "buy_orders": len(buys),
            "sell_value": billions(sum(o[O_PRICE] * o[O_VOL] for o in sells)),
            "buy_value": billions(sum(o[O_PRICE] * o[O_VOL] for o in buys)),
            "unique_items": len({o[O_TYPE] for o in filtered}),
        }

        # station stats (sell orders)
        st_count = {}
        st_value = {}
        for o in sells:
            st_count[o[O_LOC]] = st_count.get(o[O_LOC], 0) + 1
            st_value[o[O_LOC]] = st_value.get(o[O_LOC], 0.0) + o[O_PRICE] * o[O_VOL]
        ranked = sorted(st_count.keys(), key=lambda l: (-st_count[l], l))
        hub_loc = ranked[0] if ranked else None

        if type_ids is not None:
            types = {}
            for tid in type_ids:
                t_orders = [o for o in filtered if o[O_TYPE] == tid]
                hub_orders = [o for o in t_orders if o[O_LOC] == hub_loc]
                hb = [o[O_PRICE] for o in hub_orders if o[O_BUY]]
                hs = [o[O_PRICE] for o in hub_orders if not o[O_BUY]]
                buy = max(hb) if hb else None
                sell = min(hs) if hs else None
                split = (buy + sell) / 2.0 if buy is not None and sell is not None else None
                types[self.sde.types[tid]] = {
                    "buy": r2(buy),
                    "sell": r2(sell),
                    "split": r2(split),
                    "buy_orders": sum(1 for o in t_orders if o[O_BUY]),
                    "sell_orders": sum(1 for o in t_orders if not o[O_BUY]),
                }
            result["types"] = types

        if hubs_n is not None:
            result["hubs"] = [
                {"station": self.station_name(loc), "orders": st_count[loc],
                 "sell_value": billions(st_value[loc])}
                for loc in ranked[:max(hubs_n, 0)]
            ]
        return result

    def market_type(self, region_raw, type_raw):
        rid = self._resolve_region(region_raw)
        tid = self._resolve_type(type_raw)
        if tid is None:
            raise ApiError(404, "UNKNOWN_ITEMS", "Unknown type id: %s" % type_raw)
        orders = [o for o in self.all_orders()
                  if o[O_TYPE] == tid and self.region_of_order(o) == rid]
        return self._type_stats(tid, orders, name=True)

    def _type_stats(self, tid, orders, name=False):
        buys, sells, bt, st = split_filter(orders)
        sell_5 = pct5(sells, False)
        sell_vol = sum(o[O_VOL] for o in sells)
        res = {}
        if name:
            res["name"] = self.sde.types[tid]
        res.update({
            "buy": r2(max((o[O_PRICE] for o in buys), default=None)),
            "sell": r2(min((o[O_PRICE] for o in sells), default=None)),
            "buy_5pct": r2(pct5(buys, True)),
            "sell_5pct": r2(sell_5),
            "buy_orders": len(buys),
            "sell_orders": len(sells),
            "buy_threshold": r2(bt),
            "sell_threshold": r2(st),
            "buy_volume": sum(o[O_VOL] for o in buys),
            "sell_volume": sell_vol,
            "total_value": (billions(sell_5 * sell_vol)
                            if sell_5 is not None else None),
        })
        return res

    def hub_compare(self, type_raw):
        tid = self._resolve_type(type_raw)
        if tid is None:
            raise ApiError(404, "UNKNOWN_ITEMS", "Unknown type id: %s" % type_raw)
        all_orders = self.all_orders()
        result = {}
        any_hub = False
        for key, hub_name in HUBS:
            loc = self.hub_location(hub_name, key)
            hub_orders = [o for o in all_orders if o[O_LOC] == loc]
            if not hub_orders and key not in self.books:
                continue
            any_hub = True
            t_orders = [o for o in hub_orders if o[O_TYPE] == tid]
            buys, sells, _, _ = split_filter(t_orders)
            sell_5 = pct5(sells, False)
            buy_5 = pct5(buys, True)
            sell_vol = sum(o[O_VOL] for o in sells) if sells else None
            buy_vol = sum(o[O_VOL] for o in buys) if buys else None
            result[key + "_sell"] = r2(min((o[O_PRICE] for o in sells), default=None))
            result[key + "_buy"] = r2(max((o[O_PRICE] for o in buys), default=None))
            result[key + "_sell_volume"] = sell_vol
            result[key + "_buy_volume"] = buy_vol
            result[key + "_value"] = (billions(sell_5 * sell_vol)
                                      if sell_5 is not None else None)
            result[key + "_sell_5pct"] = r2(sell_5)
            result[key + "_buy_5pct"] = r2(buy_5)
        if not any_hub:
            raise ApiError(404, "NO_PRICE_DATA",
                           "No price data available for any main hub")
        return result



# --------------------------------------------------------------------------
# Reprocessing
# --------------------------------------------------------------------------
import math
import uuid

GAS_GROUPS = {711, 4168, 1980}
ORE_CATEGORY = 25
SHIP_CATEGORY = 6
STRUCTURE_SM = {"npc_station": 0.0, "citadel": 0.0, "athanor": 0.02, "tatara": 0.055}
RIG_RM = {None: 0, "t1": 1, "t2": 3}
SEC_MOD = {"highsec": 0.0, "lowsec": 0.06, "nullsec": 0.12}
IMPLANT_IM = {None: 0.0, "RX-801": 0.01, "RX-802": 0.02, "RX-804": 0.04}
DEFAULT_EFF = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}
MARKETS = {k: name for k, name in HUBS}
API_KEYS = {}
API_LOCK = threading.Lock()


class ConfigError(Exception):
    def __init__(self, path, message):
        super().__init__(message)
        self.path = path
        self.message = message


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def norm_skill(name):
    return " ".join(str(name).replace("_", " ").replace("-", " ").lower().split())


def parse_config(body):
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise ConfigError("", "Request body must be a JSON object")
    st = body.get("structure")
    if st is None:
        st = {}
    if not isinstance(st, dict):
        raise ConfigError("structure", "structure must be an object")
    stype = st.get("type")
    if stype is None:
        stype = "npc_station"
    if not isinstance(stype, str) or stype not in STRUCTURE_SM:
        raise ConfigError("structure.type", "Invalid structure type: %r" % (stype,))
    rig = st.get("rig")
    if not (rig is None or (isinstance(rig, str) and rig in RIG_RM)):
        raise ConfigError("structure.rig", "Invalid rig: %r" % (rig,))
    if stype == "npc_station" and rig is not None:
        raise ConfigError("structure.rig", "npc_station cannot have a rig")
    sec = st.get("security")
    if sec is None:
        sec = "highsec"
    if not isinstance(sec, str) or sec not in SEC_MOD:
        raise ConfigError("structure.security", "Invalid security: %r" % (sec,))
    skills_raw = body.get("skills")
    if skills_raw is None:
        skills_raw = {}
    if not isinstance(skills_raw, dict):
        raise ConfigError("skills", "skills must be an object")
    skills = {}
    exact = {}
    for name, lvl in skills_raw.items():
        if lvl is None:
            lvl = 0
        if isinstance(lvl, float) and lvl.is_integer():
            lvl = int(lvl)
        if not _is_int(lvl) or lvl < 0 or lvl > 5:
            raise ConfigError("skills.%s" % name,
                              "Skill level for %s must be an integer 0-5" % name)
        skills[norm_skill(name)] = lvl
        exact[str(name)] = lvl
    stax = body.get("sales_tax")
    if stax is not None and (not _is_num(stax) or stax < 0):
        raise ConfigError("sales_tax", "sales_tax must be a non-negative number")
    implant = body.get("implant")
    if not (implant is None or (isinstance(implant, str) and implant in IMPLANT_IM)):
        raise ConfigError("implant", "Invalid implant: %r" % (implant,))
    return {"type": stype, "rig": rig, "security": sec, "skills": skills,
            "exact_skills": exact, "implant": implant, "sales_tax": stax}


def create_key(cfg):
    key = uuid.uuid4().hex
    with API_LOCK:
        API_KEYS[key] = cfg
    return key


def get_key(key):
    with API_LOCK:
        return API_KEYS.get(key)


def skill_level(cfg, name):
    ex = cfg["exact_skills"]
    if name in ex:
        return ex[name]
    return cfg["skills"].get(norm_skill(name), 0)


def config_yield(cfg, op_level):
    pct = ((50 + RIG_RM[cfg["rig"]]) * (1 + SEC_MOD[cfg["security"]])
           * (1 + STRUCTURE_SM[cfg["type"]])
           * (1 + skill_level(cfg, "Reprocessing") * 0.03)
           * (1 + skill_level(cfg, "Reprocessing Efficiency") * 0.02)
           * (1 + op_level * 0.02)
           * (1 + IMPLANT_IM[cfg["implant"]]))
    return round(round(pct, 2) / 100.0, 6)


def scrap_yield(cfg):
    sk = cfg["skills"]
    lvl = sk.get("scrapmetal processing", sk.get("scrap reprocessing", 0))
    return round(min(50 + lvl, 55) / 100.0, 6)


class Reprocessor:
    def __init__(self, sde, efficiency=None, cfg=None):
        self.sde = sde
        self.eff = efficiency or dict(DEFAULT_EFF)
        self.cfg = cfg
        self.used = {"ore": [], "gas": [], "scrap": []}

    def category(self, tid):
        gid = self.sde.type_info.get(tid, (None, 0, 1))[0]
        if gid in GAS_GROUPS:
            return "gas"
        cat = self.sde.groups.get(gid, (None, ""))[0]
        if cat == ORE_CATEGORY:
            return "ore"
        return "scrap"

    def yield_for(self, tid):
        cat = self.category(tid)
        if self.cfg is None:
            y = self.eff[cat]
        elif cat == "scrap":
            y = scrap_yield(self.cfg)
        else:
            op = 0
            sid = self.sde.proc_skill.get(tid)
            if sid is not None and sid in self.sde.types:
                op = skill_level(self.cfg, self.sde.types[sid])
            # Legacy per-ore skill names (e.g. "Veldspar Processing").
            gid = self.sde.type_info.get(tid, (None, 0, 1))[0]
            gname = self.sde.groups.get(gid, (None, ""))[1]
            if gname:
                op = max(op, skill_level(self.cfg, gname + " Processing"))
            y = config_yield(self.cfg, op)
        return cat, y

    def reported_yields(self):
        out = {}
        for cat in ("ore", "gas", "scrap"):
            if self.used[cat]:
                out[cat] = min(self.used[cat])
            elif self.cfg is None:
                out[cat] = self.eff[cat]
            elif cat == "scrap":
                out[cat] = scrap_yield(self.cfg)
            else:
                out[cat] = config_yield(self.cfg, 0)
        return out

    def reprocessable(self, tid):
        return bool(self.sde.materials.get(tid))

    def step(self, pool):
        """Reprocess all full portions in pool. Returns (new_pool, changed)."""
        out = {}
        changed = False
        for tid, qty in pool.items():
            portion = self.sde.type_info.get(tid, (None, 0, 1))[2]
            mats = self.sde.materials.get(tid)
            n = qty // portion if mats else 0
            if n <= 0:
                out[tid] = out.get(tid, 0) + qty
                continue
            changed = True
            left = qty - n * portion
            if left:
                out[tid] = out.get(tid, 0) + left
            cat, y = self.yield_for(tid)
            self.used[cat].append(y)
            for mid, mq in mats:
                got = int(math.floor(mq * n * y + 1e-9))
                if got > 0:
                    out[mid] = out.get(mid, 0) + got
        return out, changed

    def run(self, items, drill_down):
        pool, changed = self.step(dict(items))
        while drill_down and changed:
            pool, changed = self.step(pool)
        return pool


def item_volume(sde, tid):
    gid, vol, _ = sde.type_info.get(tid, (None, 0.0, 1))
    grp = sde.groups.get(gid)
    if grp is not None and grp[0] == SHIP_CATEGORY and grp[1] in sde.ship_volumes:
        return sde.ship_volumes[grp[1]]
    return vol


def hub_prices(state, market):
    """Return {type_id: (buy, sell, buy5, sell5)} accessor or None if no data."""
    if market is None:
        return None
    hub_name = MARKETS[market]
    all_orders = state.all_orders()
    loc = state.hub_location(hub_name, market)
    hub_orders = [o for o in all_orders if o[O_LOC] == loc]
    if not hub_orders:
        return None
    by_type = {}
    for o in hub_orders:
        by_type.setdefault(o[O_TYPE], []).append(o)
    cache = {}

    def get(tid):
        # Hub-specific unit prices, rounded to cents like the market stats.
        if tid not in cache:
            buys, sells, _, _ = split_filter(by_type.get(tid, []))
            cache[tid] = (r2(max((o[O_PRICE] for o in buys), default=None)),
                          r2(min((o[O_PRICE] for o in sells), default=None)),
                          r2(pct5(buys, True)), r2(pct5(sells, False)))
        return cache[tid]
    return get


def reprocess_request(state, body, api_key):
    sde = state.sde
    cfg = None
    if api_key is not None:
        cfg = get_key(api_key.strip())
        if cfg is None:
            raise ApiError(401, "BAD_API_KEY", "Invalid API key")
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
    items = body.get("items")
    if not isinstance(items, dict) or not items:
        raise ApiError(400, "INVALID_FORMAT", "items must be a non-empty object")
    for name, q in items.items():
        if not _is_int(q) or q <= 0:
            raise ApiError(400, "INVALID_FORMAT",
                           "Quantity for %s must be a positive integer" % name)
    eff = dict(DEFAULT_EFF)
    eraw = body.get("efficiency")
    if eraw is not None:
        if not isinstance(eraw, dict):
            raise ApiError(400, "INVALID_FORMAT", "efficiency must be an object")
        for k in ("ore", "gas", "scrap"):
            v = eraw.get(k)
            if v is None:
                continue
            if not _is_num(v) or v < 0 or v > 1:
                raise ApiError(400, "INVALID_FORMAT",
                               "efficiency.%s must be a number between 0 and 1" % k)
            eff[k] = float(v)
    drill = body.get("drill_down", False)
    if drill is None:
        drill = False
    if not isinstance(drill, bool):
        raise ApiError(400, "INVALID_FORMAT", "drill_down must be a boolean")
    market = body.get("market")
    if market is not None:
        if not isinstance(market, str) or market.strip().lower() not in MARKETS:
            raise ApiError(400, "INVALID_FORMAT", "Invalid market: %r" % (market,))
        market = market.strip().lower()

    unknown = []
    resolved = {}
    for name, q in items.items():
        tid = sde.type_by_name.get(str(name).strip().lower())
        if tid is None:
            unknown.append(name)
        else:
            resolved[tid] = resolved.get(tid, 0) + q
    if unknown:
        raise ApiError(404, "UNKNOWN_ITEMS", sorted(unknown))

    rp = Reprocessor(sde, eff, cfg)
    pool = rp.run(resolved, drill)
    prices = hub_prices(state, market)

    def summarize(pool_):
        vol = 0.0
        tot = {"buy": 0.0, "sell": 0.0, "buy_5pct": 0.0, "sell_5pct": 0.0}
        for tid, q in pool_.items():
            vol += q * item_volume(sde, tid)
            if prices is not None:
                b, s_, b5, s5 = prices(tid)
                for k, v in (("buy", b), ("sell", s_), ("buy_5pct", b5),
                             ("sell_5pct", s5)):
                    if v is not None:
                        tot[k] += q * v
        res = {"volume": round(vol, 2)}
        for k, v in tot.items():
            res[k] = round(v, 2) if prices is not None else None
        return res

    products = {}
    for tid in sorted(pool, key=lambda t: sde.types[t]):
        q = pool[tid]
        if q <= 0:
            continue
        entry = {"quantity": q, "volume": round(q * item_volume(sde, tid), 2),
                 "buy": None, "sell": None}
        if prices is not None:
            b, s_, _, _ = prices(tid)
            entry["buy"] = round(q * b, 2) if b is not None else None
            entry["sell"] = round(q * s_, 2) if s_ is not None else None
        products[sde.types[tid]] = entry
    return {
        "inputs": summarize(resolved),
        "outputs": summarize(pool),
        "yields": rp.reported_yields(),
        "products": products,
    }


# --------------------------------------------------------------------------
# Compression optimizer
# --------------------------------------------------------------------------
VARIANT_LEVELS = [("base", 1.0), ("plus5", 1.05), ("plus10", 1.10), ("plus15", 1.15)]
_VARIANT_CACHE = {}


def _strip_compressed(name):
    for p in ("Batch Compressed ", "Compressed "):
        if name.startswith(p):
            return name[len(p):], True
    return name, False


def variant_of(sde, tid):
    """Classify an ore type into base/plus5/plus10/plus15 by its yield ratio
    relative to the base ore of the same group (same compression form)."""
    if tid in _VARIANT_CACHE:
        return _VARIANT_CACHE[tid]
    gid = sde.type_info.get(tid, (None, 0, 1))[0]
    gname = sde.groups.get(gid, (None, ""))[1]
    name = sde.types.get(tid, "")
    stem, comp = _strip_compressed(name)
    prefix = name[:len(name) - len(stem)]
    result = "base"
    if stem.lower() != gname.lower() and gname.lower() != "ice":
        base_tid = None
        cands_ = [prefix + gname]
        if " " in stem:
            cands_.append(prefix + stem.split(" ", 1)[1])
        for nm in cands_:
            b = sde.type_by_name.get(nm.lower())
            if b is not None and sde.type_info.get(b, (None,))[0] == gid:
                base_tid = b
                break
        mats = sde.materials.get(tid) or []
        bmats = dict(sde.materials.get(base_tid) or []) if base_tid else {}
        ratio = None
        if bmats and mats:
            num = sum(q for m, q in mats if m in bmats)
            den = sum(bmats[m] for m, _ in mats if m in bmats)
            if den > 0:
                ratio = num / den
                bp = sde.type_info.get(base_tid, (None, 0, 1))[2]
                tp = sde.type_info.get(tid, (None, 0, 1))[2]
                if bp and tp and bp != tp:
                    ratio = ratio * bp / tp
        if ratio is not None:
            best = min(VARIANT_LEVELS, key=lambda kv: abs(kv[1] - ratio))
            result = best[0]
            if ratio > 1.175:
                result = "plus15"
    _VARIANT_CACHE[tid] = result
    return result


def _num_field(body, key, default):
    v = body.get(key, default)
    if v is None:
        v = default
    if not _is_num(v) or v < 0:
        raise ApiError(400, "INVALID_FORMAT", "%s must be a non-negative number" % key)
    return float(v)


def compress_request(state, body):
    sde = state.sde
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
    mats_raw = body.get("materials")
    if not isinstance(mats_raw, dict) or not mats_raw:
        raise ApiError(400, "INVALID_FORMAT", "materials must be a non-empty object")
    for name, q in mats_raw.items():
        if isinstance(q, float) and q.is_integer():
            q = int(q)
        if not _is_int(q) or q < 0:
            raise ApiError(400, "INVALID_FORMAT",
                           "Quantity for %s must be a non-negative integer" % name)
    hubs_raw = body.get("hubs")
    if hubs_raw is None:
        hubs_raw = ["jita"]
    if isinstance(hubs_raw, str):
        hubs_raw = [hubs_raw]
    if not isinstance(hubs_raw, list) or not hubs_raw:
        raise ApiError(400, "INVALID_FORMAT", "hubs must be a non-empty list")
    hubs = []
    for h in hubs_raw:
        if not isinstance(h, str) or h.strip().lower() not in MARKETS:
            raise ApiError(400, "INVALID_FORMAT", "Invalid hub: %r" % (h,))
        k = h.strip().lower()
        if k not in hubs:
            hubs.append(k)
    cpm = _num_field(body, "cost_per_m3", 0.0)
    ctax = _num_field(body, "collateral_tax", 0.0)
    eff = {"ore": DEFAULT_EFF["ore"], "gas": DEFAULT_EFF["gas"]}
    eraw = body.get("efficiencies")
    if eraw is not None:
        if not isinstance(eraw, dict):
            raise ApiError(400, "INVALID_FORMAT", "efficiencies must be an object")
        for k in ("ore", "gas"):
            v = eraw.get(k)
            if v is None:
                continue
            if not _is_num(v) or v < 0 or v > 1:
                raise ApiError(400, "INVALID_FORMAT",
                               "efficiencies.%s must be a number between 0 and 1" % k)
            eff[k] = float(v)
    variants = {k: True for k, _ in VARIANT_LEVELS}
    vraw = body.get("ore_variants")
    if vraw is not None:
        if not isinstance(vraw, dict):
            raise ApiError(400, "INVALID_FORMAT", "ore_variants must be an object")
        for k, _ in VARIANT_LEVELS:
            v = vraw.get(k)
            if v is None:
                continue
            if not isinstance(v, bool):
                raise ApiError(400, "INVALID_FORMAT", "ore_variants.%s must be a boolean" % k)
            variants[k] = v

    unknown = []
    targets = {}
    for name, q in mats_raw.items():
        tid = sde.type_by_name.get(str(name).strip().lower())
        if tid is None:
            unknown.append(name)
        else:
            targets[tid] = targets.get(tid, 0) + int(q)
    if unknown:
        raise ApiError(404, "UNKNOWN_ITEMS", sorted(unknown))

    # ---- market data for selected hubs ----
    all_orders = state.all_orders()
    locs = {}
    for k in hubs:
        locs[state.hub_location(MARKETS[k], k)] = k
    hub_orders = [o for o in all_orders if o[O_LOC] in locs]
    by_type = {}
    for o in hub_orders:
        by_type.setdefault(o[O_TYPE], []).append(o)

    price_cache = {}
    ref_loc = state.hub_location(MARKETS[hubs[0]], hubs[0])
    val_by_type = {}
    glob_by_type = {}
    for o in all_orders:
        glob_by_type.setdefault(o[O_TYPE], []).append(o)
        if o[O_LOC] == ref_loc:
            val_by_type.setdefault(o[O_TYPE], []).append(o)

    def mat_prices(tid):
        # Material valuation uses the primary (first) selected hub's 5% prices,
        # falling back to all selected hubs, then to all known orders.
        if tid not in price_cache:
            b5 = s5 = None
            for src in (val_by_type, by_type, glob_by_type):
                buys, sells, _, _ = split_filter(src.get(tid, []))
                if b5 is None:
                    b5 = pct5(buys, True)
                if s5 is None:
                    s5 = pct5(sells, False)
                if b5 is not None and s5 is not None:
                    break
            price_cache[tid] = (b5, s5)
        return price_cache[tid]

    # ---- candidates ----
    rp = Reprocessor(sde)
    cands = []  # (tid, cat, portion, unitvol, mats{mid:qty}, eff, orders)
    for tid, lst in by_type.items():
        mats = sde.materials.get(tid)
        if not mats:
            continue
        cat = rp.category(tid)
        if cat == "scrap":
            continue
        if cat == "ore" and not variants.get(variant_of(sde, tid), True):
            continue
        mdict = {}
        for m, q in mats:
            mdict[m] = mdict.get(m, 0) + q
        if not any(mdict.get(m, 0) > 0 for m in targets if targets[m] > 0):
            continue
        sells = [o for o in lst if not o[O_BUY] and o[O_VOL] > 0]
        if not sells:
            continue
        sells.sort(key=lambda o: (o[O_PRICE], o[O_LOC], o[O_ID]))
        portion = sde.type_info.get(tid, (None, 0, 1))[2] or 1
        cands.append((tid, cat, portion, item_volume(sde, tid), mdict, eff[cat], sells))
    active_targets = [m for m in sorted(targets) if targets[m] > 0]
    if active_targets and not cands:
        raise ApiError(404, "NO_CANDIDATES",
                       "No ore or gas candidates with sell orders in the selected hubs "
                       "yield the requested materials")

    # Quick feasibility check (upper bound on yields)
    for m in active_targets:
        mx = 0
        for (tid, cat, portion, uv, md, e, sells) in cands:
            if md.get(m):
                n = sum(o[O_VOL] for o in sells) // portion
                mx += math.floor(n * md[m] * e + 1e-9)
        if mx < targets[m]:
            raise ApiError(400, "INFEASIBLE",
                           "Cannot meet target for %s: max obtainable %d < %d"
                           % (sde.types[m], mx, targets[m]))

    qty = {}
    if active_targets:
        qty = _solve_compress(cands, targets, active_targets, cpm, ctax)

    def yield_of(c, n_portions, m):
        return int(math.floor(n_portions * c[4].get(m, 0) * c[5] + 1e-9))

    def fill(c, q):
        """Greedy cheapest-first purchase of q units; returns list of (order, take)."""
        out = []
        rem = q
        for o in c[6]:
            if rem <= 0:
                break
            t = min(rem, o[O_VOL])
            out.append((o, t))
            rem -= t
        return out

    buy_list = {}
    yields_act = {}
    items_total = 0.0
    vol_total = 0.0
    for c in sorted(cands, key=lambda c: sde.types[c[0]]):
        q = qty.get(c[0], 0)
        if q <= 0:
            continue
        n = q // c[2]
        for m in c[4]:
            y = yield_of(c, n, m)
            if y > 0:
                yields_act[m] = yields_act.get(m, 0) + y
        purchases = {}
        cost = 0.0
        for o, t in fill(c, q):
            st = state.station_name(o[O_LOC])
            p = purchases.setdefault(st, [0, 0.0])
            p[0] += t
            p[1] += t * o[O_PRICE]
            cost += t * o[O_PRICE]
        vol = q * c[3]
        items_total += cost
        vol_total += vol
        buy_list[sde.types[c[0]]] = {
            "quantity": q,
            "cost": round(cost, 2),
            "volume": round(vol, 2),
            "category": c[1],
            "purchases": {
                st: {"quantity": pq, "total": round(pt, 2),
                     "avg_price": round(pt / pq, 2) if pq else 0.0}
                for st, (pq, pt) in sorted(purchases.items())
            },
        }
    shipping = vol_total * cpm
    tax = items_total * ctax
    raw_ship = 0.0
    material_value = 0.0
    excess_value = 0.0
    yields = {}
    for m in sorted(set(targets) | set(yields_act), key=lambda t: sde.types[t]):
        b5, s5 = mat_prices(m)
        b5 = b5 or 0.0
        s5 = s5 or 0.0
        tgt = targets.get(m)
        act = yields_act.get(m, 0)
        if tgt is not None:
            raw_ship += tgt * item_volume(sde, m) * cpm
            material_value += tgt * s5
        excess = act - (tgt or 0)
        if excess > 0:
            excess_value += excess * s5
        yields[sde.types[m]] = {"target": tgt, "actual": act,
                                "buy": round(act * b5, 2), "sell": round(act * s5, 2)}
    return {
        "buy_list": buy_list,
        "total": round(items_total + shipping + tax, 2),
        "shipping": round(shipping, 2),
        "collateral_tax": round(tax, 2),
        "items": round(items_total, 2),
        "raw_ship": round(raw_ship + material_value * ctax, 2),
        "material_value": round(material_value, 2),
        "excess_value": round(excess_value, 2),
        "yields": yields,
    }


def _solve_compress(cands, targets, active_targets, cpm, ctax):
    """MILP: integer portions per candidate, continuous purchases per merged
    price level (convex piecewise-linear cost), continuous yield constraints;
    floor effects are repaired afterwards and redundant portions trimmed."""
    import numpy as np
    from scipy.optimize import milp, LinearConstraint, Bounds
    from scipy.sparse import coo_matrix

    # Per candidate: max useful portions and merged price levels.
    prep = []
    for c in cands:
        portion, uv, md, e, sells = c[2], c[3], c[4], c[5], c[6]
        total_vol = sum(o[O_VOL] for o in sells)
        cap = total_vol // portion
        need = 0
        for m in active_targets:
            per = md.get(m, 0) * e
            if per > 0:
                need = max(need, int(math.ceil(targets[m] / per)) + 1)
        cap = min(cap, need)
        levels = []
        units = cap * portion
        for o in sells:
            if units <= 0:
                break
            t = min(o[O_VOL], units)
            units -= t
            unit_cost = o[O_PRICE] * (1.0 + ctax) + uv * cpm
            if levels and abs(levels[-1][0] - unit_cost) < 1e-12:
                levels[-1][1] += t
            else:
                levels.append([unit_cost, t])
        prep.append((cap, levels))

    idx = 0
    n_idx, lv_idx = [], []
    for i, c in enumerate(cands):
        n_idx.append(idx)
        idx += 1
        lv_idx.append(list(range(idx, idx + len(prep[i][1]))))
        idx += len(prep[i][1])
    nv = idx
    cost = np.zeros(nv)
    lb = np.zeros(nv)
    ub = np.zeros(nv)
    integrality = np.zeros(nv)
    ri, ci, vals, lo, hi = [], [], [], [], []
    r = 0
    for i, c in enumerate(cands):
        cap, levels = prep[i]
        ni = n_idx[i]
        integrality[ni] = 1
        ub[ni] = cap
        ri.append(r); ci.append(ni); vals.append(-float(c[2]))
        for j, (uc, vol) in zip(lv_idx[i], levels):
            ub[j] = vol
            cost[j] = uc
            ri.append(r); ci.append(j); vals.append(1.0)
        lo.append(0.0); hi.append(0.0)
        r += 1
    for m in active_targets:
        for i, c in enumerate(cands):
            per = c[4].get(m, 0) * c[5]
            if per > 0:
                ri.append(r); ci.append(n_idx[i]); vals.append(per)
        lo.append(float(targets[m])); hi.append(np.inf)
        r += 1
    A = coo_matrix((vals, (ri, ci)), shape=(r, nv)).tocsr()
    res = milp(c=cost, constraints=LinearConstraint(A, np.array(lo), np.array(hi)),
               integrality=integrality, bounds=Bounds(lb, ub),
               options={"time_limit": 20, "mip_rel_gap": 1e-7, "disp": False})
    if res.x is None:
        raise ApiError(400, "INFEASIBLE",
                       "Cannot meet material targets with available market volume")
    x = res.x
    nport = [int(round(x[n_idx[i]])) for i in range(len(cands))]

    def got(m):
        return sum(int(math.floor(nport[i] * c[4].get(m, 0) * c[5] + 1e-9))
                   for i, c in enumerate(cands) if c[4].get(m, 0) > 0)

    def portion_cost(i, k):
        """Cost of the k-th portion (0-based) of candidate i."""
        c = cands[i]
        have = k * c[2]
        need = c[2]
        tot = 0.0
        for o in c[6]:
            if have >= o[O_VOL]:
                have -= o[O_VOL]
                continue
            t = min(o[O_VOL] - have, need)
            have = 0
            tot += t * (o[O_PRICE] * (1 + ctax) + c[3] * cpm)
            need -= t
            if need <= 0:
                break
        return tot

    # repair shortfalls caused by flooring
    guard = 0
    while guard < 100000:
        short = [m for m in active_targets if got(m) < targets[m]]
        if not short:
            break
        guard += 1
        m = short[0]
        best = None
        for i, c in enumerate(cands):
            total_cap = sum(o[O_VOL] for o in c[6]) // c[2]
            if c[4].get(m, 0) <= 0 or nport[i] >= total_cap:
                continue
            mc = portion_cost(i, nport[i])
            if best is None or mc < best[0]:
                best = (mc, i)
        if best is None:
            raise ApiError(400, "INFEASIBLE",
                           "Cannot meet material targets with available market volume")
        nport[best[1]] += 1

    # trim redundant portions (most expensive last portion first)
    changed = True
    while changed:
        changed = False
        order = sorted((i for i in range(len(cands)) if nport[i] > 0),
                       key=lambda i: -portion_cost(i, nport[i] - 1))
        for i in order:
            nport[i] -= 1
            if all(got(m) >= targets[m] for m in active_targets if cands[i][4].get(m, 0) > 0):
                changed = True
                break
            nport[i] += 1
    return {c[0]: nport[i] * c[2] for i, c in enumerate(cands) if nport[i] > 0}

# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
STATE = None


def _json_body(body):
    try:
        return json.loads(body.decode("utf-8")) if body.strip() else {}
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "INVALID_FORMAT", "Body is not valid JSON")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, status, obj):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n > 0 else b""

    def _opt(self, params, name, default=None):
        if name in params and params[name]:
            return params[name][-1]
        for h in (name, "X-" + name, "X-" + name.replace("_", "-"),
                  name.replace("_", "-")):
            v = self.headers.get(h)
            if v is not None:
                return v
        return default

    def _dispatch(self, method):
        url = urlparse(self.path)
        params = parse_qs(url.query, keep_blank_values=False)
        parts = [unquote(p) for p in url.path.split("/") if p]
        try:
            if method == "POST":
                body = self._body()
                if parts == ["v1", "prices"]:
                    market = (self._opt(params, "market", "jita") or "jita").strip().lower()
                    mode = (self._opt(params, "mode", "replace") or "replace").strip().lower()
                    if mode not in ("replace", "append"):
                        raise ApiError(400, "INVALID_FORMAT",
                                       "mode must be 'replace' or 'append'")
                    loc_raw = self._opt(params, "location_id")
                    loc = None
                    if loc_raw is not None and str(loc_raw).strip() != "":
                        try:
                            loc = int(str(loc_raw).strip())
                        except ValueError:
                            raise ApiError(400, "INVALID_FORMAT",
                                           "location_id must be an integer")
                    n = STATE.ingest_prices(body, market, mode, loc)
                    return self._send(200, {"status": "PRICES_UPDATED", "count": n})
                if parts == ["v1", "config"]:
                    try:
                        data = json.loads(body.decode("utf-8")) if body.strip() else {}
                    except (ValueError, UnicodeDecodeError):
                        return self._send(404, {"code": "INVALID_VALUE", "path": "",
                                                "message": "Body is not valid JSON"})
                    try:
                        cfg = parse_config(data)
                    except ConfigError as e:
                        return self._send(404, {"code": "INVALID_VALUE",
                                                "path": e.path, "message": e.message})
                    return self._send(201, {"key": create_key(cfg)})
                if parts == ["v1", "reprocess"]:
                    api_key = self.headers.get("X-API-Key")
                    if api_key is not None and get_key(api_key.strip()) is None:
                        return self._send(401, {"code": "BAD_API_KEY"})
                    try:
                        data = json.loads(body.decode("utf-8")) if body.strip() else None
                    except (ValueError, UnicodeDecodeError):
                        raise ApiError(400, "INVALID_FORMAT", "Body is not valid JSON")
                    return self._send(201, reprocess_request(STATE, data, api_key))
                if parts == ["v1", "compress"]:
                    try:
                        data = json.loads(body.decode("utf-8")) if body.strip() else None
                    except (ValueError, UnicodeDecodeError):
                        raise ApiError(400, "INVALID_FORMAT", "Body is not valid JSON")
                    return self._send(200, compress_request(STATE, data))
                if parts == ["v1", "volumes"]:
                    n = profit_mod.ingest_volumes(STATE, body)
                    return self._send(200, {"status": "VOLUME_UPDATED", "count": n})
                if parts == ["v1", "profit", "reprocess"]:
                    data = _json_body(body)
                    return self._send(200, profit_mod.profit_reprocess(
                        STATE, data, self.headers.get("X-API-Key")))
                if parts == ["v1", "profit", "trade"]:
                    data = _json_body(body)
                    return self._send(200, profit_mod.profit_trade(
                        STATE, data, self.headers.get("X-API-Key")))
                if parts == ["v1", "stations"]:
                    n = STATE.ingest_stations(body)
                    return self._send(200, {"status": "STATIONS_UPDATED", "count": n})
            elif method == "GET":
                if len(parts) == 3 and parts[:2] == ["v1", "market"]:
                    return self._send(200, STATE.market_region(parts[2], params))
                if len(parts) == 4 and parts[:2] == ["v1", "market"]:
                    return self._send(200, STATE.market_type(parts[2], parts[3]))
                if parts == ["v1", "profit", "haul"]:
                    return self._send(200, profit_mod.profit_haul(
                        STATE, params, self.headers.get("X-API-Key")))
                if len(parts) == 3 and parts[:2] == ["v1", "hub-compare"]:
                    return self._send(200, STATE.hub_compare(parts[2]))
            return self._send(404, {"error": "NOT_FOUND",
                                    "details": "No route for %s %s" % (method, url.path)})
        except ApiError as e:
            return self._send(e.status, {"error": e.error, "details": e.details})
        except Exception as e:  # noqa
            return self._send(500, {"error": "INTERNAL_ERROR", "details": str(e)})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")


def main():
    global STATE
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--address", default="127.0.0.1")
    ap.add_argument("--sde", required=True)
    args = ap.parse_args()
    STATE = State(SDE(args.sde))
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


sys.modules.setdefault("market_tools", sys.modules[__name__])
import profit as profit_mod  # noqa: E402

if __name__ == "__main__":
    main()
