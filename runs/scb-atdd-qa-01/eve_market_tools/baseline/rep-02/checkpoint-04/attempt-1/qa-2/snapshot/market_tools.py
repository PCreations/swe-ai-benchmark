#!/usr/bin/env python3
"""Market tooling API server (stdlib only)."""
import argparse
import bisect
import bz2
import csv
import gzip
import io
import json
import os
import re
import sys
import math
import threading
import uuid
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

csv.field_size_limit(sys.maxsize)

HUBS = [
    ("jita", "Jita IV - Moon 4 - Caldari Navy Assembly Plant"),
    ("amarr", "Amarr VIII (Oris) - Emperor Family Academy"),
    ("dodixie", "Dodixie IX - Moon 20 - Federation Navy Assembly Plant"),
    ("rens", "Rens VI - Moon 8 - Brutor Tribe Treasury"),
    ("hek", "Hek VIII - Moon 12 - Boundless Creation Factory"),
]

PRICE_COLUMNS = ["order_id", "duration", "is_buy_order", "issued", "location_id",
                 "min_volume", "price", "range", "system_id", "type_id",
                 "volume_remain", "volume_total"]
STATION_COLUMNS = ["location_id", "type", "name"]
VOLUME_COLUMNS = ["date", "region_id", "type_id", "average", "highest", "lowest", "count", "volume"]


class ApiError(Exception):
    def __init__(self, status, error, details):
        super().__init__(details)
        self.status = status
        self.error = error
        self.details = details


# --------------------------------------------------------------------------
# SDE
# --------------------------------------------------------------------------

def _open_sde(sde_dir, base):
    for name in (base + ".csv.bz2", base + ".csv"):
        path = os.path.join(sde_dir, name)
        if os.path.exists(path):
            if name.endswith(".bz2"):
                return io.TextIOWrapper(bz2.open(path, "rb"), encoding="utf-8", newline="")
            return open(path, encoding="utf-8", newline="")
    return None


class SDE:
    def __init__(self, sde_dir):
        self.types = {}          # type_id -> name
        self.type_ids_by_name = {}
        self.regions = {}        # region_id -> name
        self.systems = {}        # system_id -> (name, region_id)
        self.system_by_name = {}
        self.stations = {}       # station_id -> (name, system_id, region_id)
        self.station_by_name = {}
        self.type_info = {}      # type_id -> (group_id, volume, portion_size)
        self.groups = {}         # group_id -> (category_id, group_name)
        self.materials = {}      # type_id -> [(material_id, qty)]
        self.reprocess_skill = {}  # type_id -> skill type_id
        self.ship_volumes = {}   # group name -> packaged volume
        self._load(sde_dir)
        self._load_reprocessing(sde_dir)

    def _load(self, d):
        f = _open_sde(d, "invTypes")
        if f:
            with f:
                for row in csv.DictReader(f):
                    try:
                        tid = int(row["typeID"])
                    except (ValueError, KeyError):
                        continue
                    name = row.get("typeName") or ""
                    self.types[tid] = name
                    self.type_ids_by_name.setdefault(name.lower(), tid)
                    try:
                        gid = int(row.get("groupID") or 0)
                    except ValueError:
                        gid = 0
                    try:
                        vol = float(row.get("volume") or 0)
                    except ValueError:
                        vol = 0.0
                    try:
                        portion = int(float(row.get("portionSize") or 1))
                    except ValueError:
                        portion = 1
                    self.type_info[tid] = (gid, vol, max(portion, 1))
        f = _open_sde(d, "mapRegions")
        if f:
            with f:
                for row in csv.DictReader(f):
                    try:
                        self.regions[int(row["regionID"])] = row["regionName"]
                    except (ValueError, KeyError):
                        continue
        f = _open_sde(d, "mapSolarSystems")
        if f:
            with f:
                for row in csv.DictReader(f):
                    try:
                        sid = int(row["solarSystemID"])
                        rid = int(row["regionID"])
                    except (ValueError, KeyError):
                        continue
                    self.systems[sid] = (row["solarSystemName"], rid)
                    self.system_by_name[row["solarSystemName"].lower()] = sid
        f = _open_sde(d, "staStations")
        if f:
            with f:
                for row in csv.DictReader(f):
                    try:
                        sid = int(row["stationID"])
                        sys_id = int(row["solarSystemID"])
                        rid = int(row["regionID"])
                    except (ValueError, KeyError):
                        continue
                    self.stations[sid] = (row["stationName"], sys_id, rid)
                    self.station_by_name[row["stationName"]] = sid
        self.jumps = {}
        f = _open_sde(d, "mapSolarSystemJumps")
        if f:
            with f:
                for row in csv.DictReader(f):
                    try:
                        a = int(row["fromSolarSystemID"])
                        b = int(row["toSolarSystemID"])
                    except (ValueError, KeyError):
                        continue
                    self.jumps.setdefault(a, set()).add(b)
                    self.jumps.setdefault(b, set()).add(a)

    def systems_within(self, start, max_jumps):
        """Map system_id -> jump distance for systems within max_jumps of start."""
        dist = {start: 0}
        frontier = [start]
        for j in range(1, max(max_jumps, 0) + 1):
            nxt = []
            for s in frontier:
                for n in self.jumps.get(s, ()):
                    if n not in dist:
                        dist[n] = j
                        nxt.append(n)
            frontier = nxt
            if not frontier:
                break
        return dist


    def _load_reprocessing(self, d):
        f = _open_sde(d, "invGroups")
        if f:
            with f:
                for row in csv.DictReader(f):
                    try:
                        self.groups[int(row["groupID"])] = (int(row["categoryID"]), row.get("groupName") or "")
                    except (ValueError, KeyError):
                        continue
        f = _open_sde(d, "invTypeMaterials")
        if f:
            with f:
                for row in csv.DictReader(f):
                    try:
                        tid = int(row["typeID"])
                        mid = int(row["materialTypeID"])
                        q = int(float(row["quantity"]))
                    except (ValueError, KeyError):
                        continue
                    self.materials.setdefault(tid, []).append((mid, q))
        f = _open_sde(d, "dgmTypeAttributes")
        if f:
            with f:
                for row in csv.DictReader(f):
                    if row.get("attributeID") != "790":
                        continue
                    try:
                        tid = int(row["typeID"])
                        v = row.get("valueFloat")
                        if v in (None, "", "None"):
                            v = row.get("valueInt")
                        self.reprocess_skill[tid] = int(float(v))
                    except (ValueError, KeyError, TypeError):
                        continue
        path = os.path.join(d, "ship_volumes.yaml")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.split("#", 1)[0].strip()
                    if ":" not in line:
                        continue
                    k, v = line.rsplit(":", 1)
                    try:
                        self.ship_volumes[k.strip().strip("'\"")] = float(v.strip())
                    except ValueError:
                        continue

    def category(self, tid):
        gid = self.type_info.get(tid, (0, 0.0, 1))[0]
        return self.groups.get(gid, (None, ""))[0]

    def reprocess_kind(self, tid):
        gid = self.type_info.get(tid, (0, 0.0, 1))[0]
        cat, gname = self.groups.get(gid, (None, ""))
        if cat == 25:
            return "ore"
        gl = gname.lower()
        if gid in (711, 4168) or "gas" in gl and ("cloud" in gl or "compressed" in gl):
            return "gas"
        return "scrap"

    def volume(self, tid):
        gid, vol, _ = self.type_info.get(tid, (0, 0.0, 1))
        cat, gname = self.groups.get(gid, (None, ""))
        if cat == 6 and gname in self.ship_volumes:
            return self.ship_volumes[gname]
        return vol


# --------------------------------------------------------------------------
# Parsing helpers
# --------------------------------------------------------------------------

def _parse_bool(v):
    s = v.strip().lower()
    if s in ("true", "1", "t", "yes", "y"):
        return True
    if s in ("false", "0", "f", "no", "n"):
        return False
    raise ValueError("invalid boolean %r" % v)


def _parse_int(v):
    s = v.strip()
    try:
        return int(s)
    except ValueError:
        f = float(s)
        if f != int(f):
            raise ValueError("invalid integer %r" % v)
        return int(f)


def _parse_iso(v):
    s = v.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _decode_csv(body):
    if not body:
        raise ApiError(400, "INVALID_FORMAT", "Request body is empty; expected gzipped CSV bytes")
    try:
        raw = gzip.decompress(body)
    except (OSError, EOFError, zlib.error) as e:
        raise ApiError(400, "INVALID_FORMAT", "Failed to decompress gzip payload: %s" % e)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ApiError(400, "INVALID_FORMAT", "CSV payload is not valid UTF-8: %s" % e)
    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
    except csv.Error as e:
        raise ApiError(400, "INVALID_FORMAT", "Failed to parse CSV: %s" % e)
    if not rows:
        raise ApiError(400, "INVALID_FORMAT", "CSV payload has no header row")
    return rows


def _check_header(header, expected):
    cols = [c.strip() for c in header]
    if len(cols) != len(set(cols)) or set(cols) != set(expected):
        missing = [c for c in expected if c not in cols]
        extra = [c for c in cols if c not in expected]
        parts = []
        if missing:
            parts.append("missing columns: %s" % ", ".join(missing))
        if extra:
            parts.append("unexpected columns: %s" % ", ".join(extra))
        if len(cols) != len(set(cols)):
            parts.append("duplicate columns")
        raise ApiError(400, "INVALID_FORMAT",
                       "CSV columns must exactly match %s (%s)" % (", ".join(expected), "; ".join(parts)))
    return {c: i for i, c in enumerate(cols)}


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

class Order:
    __slots__ = ("order_id", "duration", "is_buy", "issued", "location_id", "min_volume",
                 "price", "range", "system_id", "type_id", "volume_remain", "volume_total",
                 "region_id")


class Store:
    def __init__(self, sde):
        self.sde = sde
        self.lock = threading.RLock()
        self.books = {}        # market -> {order_id: Order}
        self.custom_stations = {}  # location_id -> (name, type)
        self._cache = None
        self.effective_ts = None
        self.history = {}  # (region_id, type_id) -> {date: (average, volume)}
        self.history_dates = set()

    def invalidate(self):
        self._cache = None

    # ---- ingestion ----
    def ingest_prices(self, body, market, mode, location_filter):
        rows = _decode_csv(body)
        idx = _check_header(rows[0], PRICE_COLUMNS)
        parsed = []
        eff_ts = None
        for lineno, row in enumerate(rows[1:], start=2):
            if not row or all(not c.strip() for c in row):
                continue
            if len(row) != len(idx):
                raise ApiError(400, "INVALID_FORMAT",
                               "Row %d has %d fields, expected %d" % (lineno, len(row), len(idx)))
            try:
                o = Order()
                o.order_id = _parse_int(row[idx["order_id"]])
                o.duration = _parse_int(row[idx["duration"]])
                o.is_buy = _parse_bool(row[idx["is_buy_order"]])
                o.issued = _parse_iso(row[idx["issued"]])
                o.location_id = _parse_int(row[idx["location_id"]])
                o.min_volume = _parse_int(row[idx["min_volume"]])
                o.price = float(row[idx["price"]])
                o.range = row[idx["range"]]
                o.system_id = _parse_int(row[idx["system_id"]])
                o.type_id = _parse_int(row[idx["type_id"]])
                o.volume_remain = _parse_int(row[idx["volume_remain"]])
                o.volume_total = _parse_int(row[idx["volume_total"]])
            except (ValueError, TypeError) as e:
                raise ApiError(400, "INVALID_FORMAT", "Row %d has an invalid value: %s" % (lineno, e))
            if eff_ts is None or o.issued > eff_ts:
                eff_ts = o.issued
            if location_filter is not None and o.location_id != location_filter:
                continue
            o.region_id = None
            parsed.append(o)
        with self.lock:
            if eff_ts is not None:
                self.effective_ts = eff_ts
            if mode == "replace" or market not in self.books:
                book = {}
            else:
                book = dict(self.books[market])
            for o in parsed:
                cur = book.get(o.order_id)
                if cur is None or o.issued >= cur.issued:
                    book[o.order_id] = o
            self.books[market] = book
            self.invalidate()
        return len(parsed)

    def _system_from_name(self, name):
        """Resolve the solar system a structure is in from the start of its name."""
        name = (name or "").strip()
        if not name:
            return None
        head = name.split(" - ")[0].strip().lower()
        sid = self.sde.system_by_name.get(head)
        if sid is not None:
            return sid
        words = name.split()
        for n in range(len(words), 0, -1):
            sid = self.sde.system_by_name.get(" ".join(words[:n]).lower())
            if sid is not None:
                return sid
        return None

    def _region_for(self, o, loc_cache):
        lid = o.location_id
        if lid in loc_cache:
            rid = loc_cache[lid]
        else:
            rid = None
            st = self.sde.stations.get(lid)
            if st:
                rid = st[2]
            else:
                cs = self.custom_stations.get(lid)
                if cs:
                    sid = self._system_from_name(cs[0])
                    if sid is not None and sid in self.sde.systems:
                        rid = self.sde.systems[sid][1]
            loc_cache[lid] = rid
        if rid is not None:
            return rid
        s = self.sde.systems.get(o.system_id)
        if s:
            return s[1]
        return None

    def ingest_stations(self, body):
        rows = _decode_csv(body)
        idx = _check_header(rows[0], STATION_COLUMNS)
        parsed = []
        for lineno, row in enumerate(rows[1:], start=2):
            if not row or all(not c.strip() for c in row):
                continue
            if len(row) != len(idx):
                raise ApiError(400, "INVALID_FORMAT",
                               "Row %d has %d fields, expected %d" % (lineno, len(row), len(idx)))
            try:
                lid = _parse_int(row[idx["location_id"]])
            except ValueError as e:
                raise ApiError(400, "INVALID_FORMAT", "Row %d has an invalid location_id: %s" % (lineno, e))
            typ = row[idx["type"]].strip()
            if typ not in ("Structure", "Station"):
                raise ApiError(400, "INVALID_FORMAT",
                               "Row %d has invalid type %r (expected Structure or Station)" % (lineno, typ))
            parsed.append((lid, row[idx["name"]], typ))
        with self.lock:
            for lid, name, typ in parsed:
                self.custom_stations[lid] = (name, typ)
            self.invalidate()
        return len(parsed)

    def ingest_volumes(self, body):
        rows = _decode_csv(body)
        idx = _check_header(rows[0], VOLUME_COLUMNS)
        parsed = []
        for lineno, row in enumerate(rows[1:], start=2):
            if not row or all(not c.strip() for c in row):
                continue
            if len(row) != len(idx):
                raise ApiError(400, "INVALID_FORMAT",
                               "Row %d has %d fields, expected %d" % (lineno, len(row), len(idx)))
            try:
                d = datetime.strptime(row[idx["date"]].strip()[:10], "%Y-%m-%d").date()
                rid = _parse_int(row[idx["region_id"]])
                tid = _parse_int(row[idx["type_id"]])
                avg = float(row[idx["average"]])
                vol = float(row[idx["volume"]])
            except (ValueError, TypeError) as e:
                raise ApiError(400, "INVALID_FORMAT", "Row %d has an invalid value: %s" % (lineno, e))
            parsed.append((d, rid, tid, avg, vol))
        with self.lock:
            for d, rid, tid, avg, vol in parsed:
                self.history.setdefault((rid, tid), {})[d] = (avg, vol)
                self.history_dates.add(d)
        return len(parsed)

    def daily_stats(self, rid, tid):
        """Average daily (value, volume) over the history window; missing days count as 0."""
        with self.lock:
            if not self.history_dates:
                return 0.0, 0.0
            hist = self.history.get((rid, tid))
            if hist is None:
                if rid is None or rid not in self.history_regions():
                    # No history uploaded for this region: use the item's
                    # history regardless of region.
                    merged = {}
                    for (r, t), h in self.history.items():
                        if t != tid:
                            continue
                        for d, (a, v) in h.items():
                            pa, pv = merged.get(d, (0.0, 0.0))
                            tv = pv + v
                            merged[d] = ((pa * pv + a * v) / tv if tv else a, tv)
                    hist = merged
            if not hist:
                return 0.0, 0.0
            days = max((max(self.history_dates) - min(self.history_dates)).days + 1, 1)
            value = sum(a * v for a, v in hist.values())
            volume = sum(v for _, v in hist.values())
        return value / days, volume / days

    def history_regions(self):
        regs = getattr(self, "_hist_regions", None)
        if regs is None or regs[0] != len(self.history):
            regs = (len(self.history), {r for r, _ in self.history})
            self._hist_regions = regs
        return regs[1]

    def station_name(self, lid):
        st = self.sde.stations.get(lid)
        if st:
            return st[0]
        cs = self.custom_stations.get(lid)
        if cs:
            return cs[0]
        return str(lid)

    # ---- views ----
    def view(self):
        with self.lock:
            if self._cache is not None:
                return self._cache
            merged = {}
            for book in self.books.values():
                for oid, o in book.items():
                    cur = merged.get(oid)
                    if cur is None or o.issued > cur.issued:
                        merged[oid] = o
            by_region = {}
            by_location = {}
            loc_cache = {}
            for o in merged.values():
                o.region_id = self._region_for(o, loc_cache)
                by_region.setdefault(o.region_id, []).append(o)
                by_location.setdefault(o.location_id, []).append(o)
            self._cache = {
                "by_region": by_region,
                "by_location": by_location,
                "markets": {m for m, b in self.books.items() if b},
            }
            return self._cache


# --------------------------------------------------------------------------
# Analytics
# --------------------------------------------------------------------------

def _r2(x):
    if x is None:
        return None
    return round(x, 2)


def _bil(x):
    if x is None:
        return None
    return round(x / 1e9, 2)


def group_by_type(orders):
    res = {}
    for o in orders:
        ent = res.get(o.type_id)
        if ent is None:
            ent = res[o.type_id] = ([], [])
        (ent[0] if o.is_buy else ent[1]).append(o)
    return res


def thresholds(buys, sells):
    """Return (max_buy, min_sell, buy_threshold, sell_threshold)."""
    max_buy = max((o.price for o in buys), default=None)
    min_sell = min((o.price for o in sells), default=None)
    bt = max_buy * 0.1 if max_buy is not None else None
    st = min_sell * 10 if min_sell is not None else None
    return max_buy, min_sell, bt, st


def apply_filter(buys, sells, bt, st):
    fb = [o for o in buys if bt is None or o.price >= bt]
    fs = [o for o in sells if st is None or o.price <= st]
    return fb, fs


def pct5(orders, buy):
    if not orders:
        return None
    srt = sorted(orders, key=lambda o: -o.price if buy else o.price)
    total = sum(o.volume_remain for o in srt)
    if total <= 0:
        return None
    target = total * 0.05
    acc = 0.0
    val = 0.0
    for o in srt:
        take = min(o.volume_remain, target - acc)
        if take <= 0:
            break
        acc += take
        val += take * o.price
        if acc >= target:
            break
    if acc <= 0:
        return None
    return val / acc


def find_hub(orders):
    """Location with most sell orders (ties: most orders, then lowest id)."""
    counts = {}
    for o in orders:
        c = counts.setdefault(o.location_id, [0, 0])
        if not o.is_buy:
            c[0] += 1
        c[1] += 1
    if not counts:
        return None
    return min(counts.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))[0]


class RegionAnalysis:
    def __init__(self, orders):
        self.orders = orders
        self.hub = find_hub(orders)
        self.by_type = group_by_type(orders)
        hub_orders = [o for o in orders if o.location_id == self.hub]
        self.hub_by_type = group_by_type(hub_orders)
        self.filtered = {}  # type_id -> (fbuys, fsells, bt, st)
        for tid, (buys, sells) in self.by_type.items():
            _, _, bt, st = thresholds(buys, sells)
            fb, fs = apply_filter(buys, sells, bt, st)
            self.filtered[tid] = (fb, fs, bt, st)

    def hub_quote(self, tid):
        fb, fs, bt, st = self.filtered.get(tid, ([], [], None, None))
        hb = [o for o in fb if o.location_id == self.hub]
        hs = [o for o in fs if o.location_id == self.hub]
        buy = max((o.price for o in hb), default=None)
        sell = min((o.price for o in hs), default=None)
        return buy, sell, hb, hs


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

STRUCTURE_SM = {"npc_station": 0.0, "citadel": 0.0, "athanor": 0.02, "tatara": 0.055}
RIG_RM = {None: 0, "t1": 1, "t2": 3}
SECURITY_SEC = {"highsec": 0.0, "lowsec": 0.06, "nullsec": 0.12}
IMPLANT_IM = {None: 0.0, "RX-801": 0.01, "RX-802": 0.02, "RX-804": 0.04}
DEFAULT_EFFICIENCY = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}


class ConfigError(Exception):
    def __init__(self, path, message):
        super().__init__(message)
        self.path = path
        self.message = message


class RawResponse(Exception):
    def __init__(self, status, payload):
        super().__init__(status)
        self.status = status
        self.payload = payload


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _enum(value, allowed, path, label):
    if value is None and None in allowed:
        return None
    if isinstance(value, str) and value in allowed:
        return value
    opts = ", ".join("null" if a is None else '"%s"' % a for a in allowed)
    raise ConfigError(path, "Invalid %s %s; expected one of: %s" % (label, json.dumps(value), opts))


def parse_config(body):
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise ConfigError("", "Request body must be a JSON object")
    structure = body.get("structure")
    if structure is None:
        structure = {}
    if not isinstance(structure, dict):
        raise ConfigError("structure", "structure must be an object or null")
    stype = structure.get("type")
    stype = "npc_station" if stype is None else _enum(stype, list(STRUCTURE_SM), "structure.type", "structure type")
    rig = _enum(structure.get("rig"), [None, "t1", "t2"], "structure.rig", "rig")
    if stype == "npc_station" and rig is not None:
        raise ConfigError("structure.rig", "npc_station cannot have a rig; rig must be null")
    sec = structure.get("security")
    sec = "highsec" if sec is None else _enum(sec, list(SECURITY_SEC), "structure.security", "security")
    skills_in = body.get("skills")
    if skills_in is None:
        skills_in = {}
    if not isinstance(skills_in, dict):
        raise ConfigError("skills", "skills must be an object mapping skill names to levels")
    skills = {}
    for name, lvl in skills_in.items():
        if lvl is None:
            lvl = 0
        if not _is_int(lvl) and not (isinstance(lvl, float) and lvl.is_integer()):
            raise ConfigError("skills.%s" % name, "Skill level for %s must be an integer 0-5" % name)
        lvl = int(lvl)
        if lvl < 0 or lvl > 5:
            raise ConfigError("skills.%s" % name, "Skill level for %s must be between 0 and 5" % name)
        skills[str(name).lower()] = lvl
    implant = _enum(body.get("implant"), [None, "RX-801", "RX-802", "RX-804"], "implant", "implant")
    tax = body.get("sales_tax")
    if tax is not None:
        if not _is_num(tax) or tax < 0 or tax > 100:
            raise ConfigError("sales_tax", "sales_tax must be a non-negative number")
        tax = _norm_pct(tax)
    return {"type": stype, "rig": rig, "security": sec, "skills": skills, "implant": implant,
            "sales_tax": tax}


def _norm_pct(v):
    """Accept fractions (0.04) or percentages (4) and return a fraction."""
    v = float(v)
    return v / 100.0 if v >= 1 else v


TICK_DIGITS = 4


def _tick(p):
    if p <= 0:
        return 0.01
    digits = int(math.floor(math.log10(p) + 1e-12)) + 1
    return max(10.0 ** (digits - TICK_DIGITS), 0.01)


def _clean(x):
    return round(x, 2)


def _int_tick(p):
    """Integer tick for prices >= 1 ISK: only the 4 leftmost integer digits may change."""
    digits = len(str(int(math.floor(p))))
    return 10 ** max(digits - TICK_DIGITS, 0)


def undercut(p):
    """Largest valid price strictly below p."""
    if p <= 1:
        t = 0.01
        return max(_clean(math.ceil(p / t - 1e-9) * t - t), 0.01)
    t = _int_tick(p)
    x = int(math.ceil(p / t - 1e-9)) * t - t
    if x <= 0:
        x = 1
    return x


def overbid(p):
    """Smallest valid price strictly above p."""
    if p < 1:
        t = 0.01
        return _clean(math.floor(p / t + 1e-9) * t + t)
    t = _int_tick(p)
    return float(int(math.floor(p / t + 1e-9)) * t + t)


def _intify(x):
    """Prices on a whole-ISK tick (>= 1000 ISK) are integers."""
    if x >= 1000 and abs(x - round(x)) < 1e-9:
        return int(round(x))
    return x


class App:
    def __init__(self, sde):
        self.sde = sde
        self.store = Store(sde)
        self.api_keys = {}
        self.keys_lock = threading.Lock()
        self.hub_locations = {}
        for key, name in HUBS:
            self.hub_locations[key] = sde.station_by_name.get(name)

    def _region(self, region_str):
        try:
            rid = int(region_str)
        except ValueError:
            rid = None
            for k, v in self.sde.regions.items():
                if v.lower() == region_str.lower():
                    rid = k
                    break
        if rid is None or rid not in self.sde.regions:
            raise ApiError(404, "UNKNOWN_ITEMS", "Unknown region: %s" % region_str)
        return rid

    def _type(self, type_str):
        type_str = type_str.strip()
        try:
            tid = int(type_str)
        except ValueError:
            tid = self.sde.type_ids_by_name.get(type_str.lower())
        if tid is None or tid not in self.sde.types:
            return None
        return tid

    def _types(self, raw):
        ids, unknown = [], []
        for part in raw.split(","):
            if not part.strip():
                continue
            tid = self._type(part)
            if tid is None:
                unknown.append(part.strip())
            else:
                ids.append(tid)
        if unknown:
            raise ApiError(404, "UNKNOWN_ITEMS", "Unknown type ids: %s" % ", ".join(unknown))
        return ids

    # ---- endpoints ----
    def post_prices(self, body, params):
        market = (params.get("market") or "jita").strip() or "jita"
        mode = (params.get("mode") or "replace").strip().lower()
        if mode not in ("replace", "append"):
            raise ApiError(400, "INVALID_FORMAT", "mode must be 'replace' or 'append'")
        loc = params.get("location_id")
        loc_filter = None
        if loc not in (None, ""):
            try:
                loc_filter = int(loc)
            except ValueError:
                raise ApiError(400, "INVALID_FORMAT", "location_id must be an integer")
        count = self.store.ingest_prices(body, market.lower(), mode, loc_filter)
        return 200, {"status": "PRICES_UPDATED", "count": count}

    def post_stations(self, body, params):
        count = self.store.ingest_stations(body)
        return 200, {"status": "STATIONS_UPDATED", "count": count}

    def get_region(self, region_str, params):
        rid = self._region(region_str)
        type_ids = None
        if params.get("type_ids") is not None:
            type_ids = self._types(params["type_ids"])
        hubs_n = None
        if params.get("hubs") is not None:
            try:
                hubs_n = int(params["hubs"])
            except ValueError:
                raise ApiError(400, "INVALID_FORMAT", "hubs must be an integer")
        view = self.store.view()
        orders = view["by_region"].get(rid, [])
        ra = RegionAnalysis(orders)
        sell_orders = buy_orders = 0
        sell_value = buy_value = 0.0
        uniq = set()
        loc_stats = {}
        for tid, (fb, fs, _, _) in ra.filtered.items():
            if fb or fs:
                uniq.add(tid)
            buy_orders += len(fb)
            sell_orders += len(fs)
            for o in fb:
                buy_value += o.price * o.volume_remain
            for o in fs:
                v = o.price * o.volume_remain
                sell_value += v
                ls = loc_stats.setdefault(o.location_id, [0, 0.0])
                ls[0] += 1
                ls[1] += v
        result = {
            "name": self.sde.regions[rid],
            "sell_orders": sell_orders,
            "buy_orders": buy_orders,
            "sell_value": _bil(sell_value),
            "buy_value": _bil(buy_value),
            "unique_items": len(uniq),
        }
        if type_ids is not None:
            types = {}
            for tid in type_ids:
                buy, sell, _, _ = ra.hub_quote(tid)
                fb, fs, _, _ = ra.filtered.get(tid, ([], [], None, None))
                split = (buy + sell) / 2 if buy is not None and sell is not None else None
                types[self.sde.types[tid]] = {
                    "buy": _r2(buy),
                    "sell": _r2(sell),
                    "split": _r2(split),
                    "buy_orders": len(fb),
                    "sell_orders": len(fs),
                }
            result["types"] = types
        if hubs_n is not None:
            ranked = sorted(loc_stats.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))
            result["hubs"] = [
                {"station": self.store.station_name(lid), "orders": c, "sell_value": _bil(v)}
                for lid, (c, v) in ranked[:max(hubs_n, 0)]
            ]
        return 200, result

    def get_region_type(self, region_str, type_str):
        rid = self._region(region_str)
        tid = self._type(type_str)
        if tid is None:
            raise ApiError(404, "UNKNOWN_ITEMS", "Unknown type id: %s" % type_str)
        view = self.store.view()
        orders = [o for o in view["by_region"].get(rid, []) if o.type_id == tid]
        buys = [o for o in orders if o.is_buy]
        sells = [o for o in orders if not o.is_buy]
        _, _, bt, st = thresholds(buys, sells)
        fb, fs = apply_filter(buys, sells, bt, st)
        return 200, self._type_stats(tid, fb, fs, bt, st)

    def _type_stats(self, tid, fb, fs, bt, st):
        buy = max((o.price for o in fb), default=None)
        sell = min((o.price for o in fs), default=None)
        b5 = pct5(fb, True)
        s5 = pct5(fs, False)
        bv = sum(o.volume_remain for o in fb)
        sv = sum(o.volume_remain for o in fs)
        return {
            "name": self.sde.types[tid],
            "buy": _r2(buy),
            "sell": _r2(sell),
            "buy_5pct": _r2(b5),
            "sell_5pct": _r2(s5),
            "buy_orders": len(fb),
            "sell_orders": len(fs),
            "buy_threshold": _r2(bt),
            "sell_threshold": _r2(st),
            "buy_volume": bv,
            "sell_volume": sv,
            "total_value": _bil(s5 * sv) if s5 is not None else None,
        }

    def get_hub_compare(self, type_str):
        tid = self._type(type_str)
        if tid is None:
            raise ApiError(404, "UNKNOWN_ITEMS", "Unknown type id: %s" % type_str)
        view = self.store.view()
        result = {}
        any_hub = False
        for key, _ in HUBS:
            lid = self.hub_locations.get(key)
            hub_orders = view["by_location"].get(lid, []) if lid is not None else []
            if not hub_orders:
                if key in view["markets"]:
                    # Book exists but none at canonical station: use the book's own hub.
                    book = list(self.store.books.get(key, {}).values())
                    h = find_hub(book)
                    hub_orders = [o for o in book if o.location_id == h]
                if not hub_orders:
                    continue
            any_hub = True
            buys = [o for o in hub_orders if o.type_id == tid and o.is_buy]
            sells = [o for o in hub_orders if o.type_id == tid and not o.is_buy]
            _, _, bt, st = thresholds(buys, sells)
            fb, fs = apply_filter(buys, sells, bt, st)
            buy = max((o.price for o in fb), default=None)
            sell = min((o.price for o in fs), default=None)
            b5 = pct5(fb, True)
            s5 = pct5(fs, False)
            sv = sum(o.volume_remain for o in fs) if fs else None
            bv = sum(o.volume_remain for o in fb) if fb else None
            result[key + "_sell"] = _r2(sell)
            result[key + "_buy"] = _r2(buy)
            result[key + "_sell_volume"] = sv
            result[key + "_buy_volume"] = bv
            result[key + "_value"] = _bil(s5 * sv) if s5 is not None and sv is not None else None
            result[key + "_sell_5pct"] = _r2(s5)
            result[key + "_buy_5pct"] = _r2(b5)
        if not any_hub:
            raise ApiError(404, "NO_PRICE_DATA", "No price data is available for any of the main hubs")
        return 200, result


    # ---- reprocessing ----
    def post_config(self, body_bytes):
        try:
            body = json.loads(body_bytes.decode("utf-8")) if body_bytes.strip() else {}
        except (ValueError, UnicodeDecodeError) as e:
            raise ApiError(400, "INVALID_FORMAT", "Request body must be valid JSON: %s" % e)
        try:
            cfg = parse_config(body)
        except ConfigError as e:
            raise RawResponse(404, {"code": "INVALID_VALUE", "path": e.path, "message": e.message})
        key = uuid.uuid4().hex
        with self.keys_lock:
            self.api_keys[key] = cfg
        return 201, {"key": key}

    def _config_yield(self, cfg, tid, kind):
        skills = cfg["skills"]
        if kind == "scrap":
            return min(50 + skills.get("scrapmetal processing", 0), 55) / 100.0
        op = 0
        skill_id = self.sde.reprocess_skill.get(tid)
        if skill_id is not None and skill_id in self.sde.types:
            op = skills.get(self.sde.types[skill_id].lower(), 0)
        y = ((50 + RIG_RM[cfg["rig"]]) * (1 + SECURITY_SEC[cfg["security"]]) * (1 + STRUCTURE_SM[cfg["type"]])
             * (1 + skills.get("reprocessing", 0) * 0.03) * (1 + skills.get("reprocessing efficiency", 0) * 0.02)
             * (1 + op * 0.02) * (1 + IMPLANT_IM[cfg["implant"]]))
        return round(y, 2) / 100.0

    def _hub_orders(self, key):
        view = self.store.view()
        lid = self.hub_locations.get(key)
        hub_orders = view["by_location"].get(lid, []) if lid is not None else []
        if not hub_orders and key in view["markets"]:
            book = list(self.store.books.get(key, {}).values())
            h = find_hub(book)
            hub_orders = [o for o in book if o.location_id == h]
        return hub_orders

    def _region_analysis(self, rid):
        view = self.store.view()
        with self.store.lock:
            cache = view.setdefault("region_analysis", {})
            ra = cache.get(rid)
            if ra is None:
                ra = cache[rid] = RegionAnalysis(view["by_region"].get(rid, []))
        return ra

    def _depth_prices(self, hub_keys, tid):
        """5% depth (buy, sell) over the hubs' regions, outliers removed per region."""
        fb_all, fs_all = [], []
        seen = set()
        for k in hub_keys:
            rid = self._hub_region(k, self._hub_orders(k))
            if rid in seen:
                continue
            seen.add(rid)
            fb, fs, _, _ = self._region_analysis(rid).filtered.get(tid, ([], [], None, None))
            fb_all.extend(fb)
            fs_all.extend(fs)
        return pct5(fb_all, True), pct5(fs_all, False)

    def post_reprocess(self, body_bytes, api_key):
        try:
            body = json.loads(body_bytes.decode("utf-8")) if body_bytes.strip() else None
        except (ValueError, UnicodeDecodeError) as e:
            raise ApiError(400, "INVALID_FORMAT", "Request body must be valid JSON: %s" % e)
        cfg = None
        if api_key is not None:
            with self.keys_lock:
                cfg = self.api_keys.get(api_key.strip())
            if cfg is None:
                raise RawResponse(401, {"code": "BAD_API_KEY"})
        if not isinstance(body, dict):
            raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
        items = body.get("items")
        if not isinstance(items, dict):
            raise ApiError(400, "INVALID_FORMAT", "items must be an object mapping item names to quantities")
        for name, q in items.items():
            if not _is_int(q) or q <= 0:
                raise ApiError(400, "INVALID_FORMAT", "Quantity for %s must be a positive integer" % name)
        eff = dict(DEFAULT_EFFICIENCY)
        eff_in = body.get("efficiency")
        if eff_in is not None:
            if not isinstance(eff_in, dict):
                raise ApiError(400, "INVALID_FORMAT", "efficiency must be an object")
            for k, v in eff_in.items():
                if k not in eff:
                    raise ApiError(400, "INVALID_FORMAT", "Unknown efficiency category: %s" % k)
                if v is None:
                    continue
                if not _is_num(v) or v < 0 or v > 1:
                    raise ApiError(400, "INVALID_FORMAT", "efficiency.%s must be a number between 0 and 1" % k)
                eff[k] = float(v)
        drill = body.get("drill_down", False)
        if drill is None:
            drill = False
        if not isinstance(drill, bool):
            raise ApiError(400, "INVALID_FORMAT", "drill_down must be a boolean")
        market = body.get("market")
        market_key = None
        if market is not None:
            if not isinstance(market, str) or market.strip().lower() not in [k for k, _ in HUBS]:
                raise ApiError(400, "INVALID_FORMAT",
                               "market must be one of Jita, Amarr, Dodixie, Rens, Hek or null")
            market_key = market.strip().lower()

        inputs = {}
        unknown = []
        for name, q in items.items():
            tid = self.sde.type_ids_by_name.get(str(name).strip().lower())
            if tid is None:
                unknown.append(name)
            else:
                inputs[tid] = inputs.get(tid, 0) + q
        if unknown:
            raise ApiError(404, "UNKNOWN_ITEMS", sorted(unknown))

        used = {"ore": [], "gas": [], "scrap": []}
        # With a config key, each category uses a single yield: the lowest
        # per-item yield among the items of that category that get processed.
        fixed = {}

        def mult_for(tid):
            kind = self.sde.reprocess_kind(tid)
            if kind in fixed:
                m = fixed[kind]
            else:
                m = self._config_yield(cfg, tid, kind) if cfg is not None else eff[kind]
            used[kind].append(m)
            return m

        def process(current):
            """Reprocess every full portion in `current`; return new products dict and whether anything changed."""
            out = {}
            changed = False
            for tid, qty in current.items():
                mats = self.sde.materials.get(tid)
                portion = self.sde.type_info.get(tid, (0, 0.0, 1))[2]
                if not mats or qty < portion:
                    out[tid] = out.get(tid, 0) + qty
                    continue
                changed = True
                portions = qty // portion
                leftover = qty - portions * portion
                if leftover:
                    out[tid] = out.get(tid, 0) + leftover
                m = mult_for(tid)
                base = {}
                for mid, mq in mats:
                    base[mid] = base.get(mid, 0) + mq * portions
                for mid, total in base.items():
                    got = int(math.floor(total * m + 1e-9))
                    if got > 0:
                        out[mid] = out.get(mid, 0) + got
            return out, changed

        def run_all():
            prods, _ = process(dict(inputs))
            if drill:
                for _ in range(100):
                    prods, changed = process(prods)
                    if not changed:
                        break
            return prods

        products = run_all()
        if cfg is not None:
            for _ in range(10):
                new_fixed = {k: min(v) for k, v in used.items() if v}
                if new_fixed == fixed:
                    break
                fixed = new_fixed
                for v in used.values():
                    v.clear()
                products = run_all()

        # pricing
        quotes = None
        if market_key is not None:
            hub_orders = self._hub_orders(market_key)
            if hub_orders:
                by_type = group_by_type(hub_orders)
                quotes = {}

                def quote(tid):
                    if tid not in quotes:
                        buys, sells = by_type.get(tid, ([], []))
                        _, _, bt, st = thresholds(buys, sells)
                        fb, fs = apply_filter(buys, sells, bt, st)
                        # Top of book comes from the hub station's own book;
                        # 5% depth is taken over the hub's region.
                        b5, s5 = self._depth_prices([market_key], tid)
                        quotes[tid] = (max((o.price for o in fb), default=None),
                                       min((o.price for o in fs), default=None),
                                       b5, s5)
                    return quotes[tid]

        def summary(d):
            vol = sum(q * self.sde.volume(t) for t, q in d.items())
            res = {"volume": round(vol, 2), "buy": None, "sell": None, "buy_5pct": None, "sell_5pct": None}
            if quotes is not None:
                tot = [0.0, 0.0, 0.0, 0.0]
                for t, q in d.items():
                    for i, p in enumerate(quote(t)):
                        if p is not None:
                            # top-of-book prices are quoted to 2 decimals; 5% depth
                            # prices are used at full precision.
                            tot[i] += (round(p, 2) if i < 2 else p) * q
                res["buy"], res["sell"], res["buy_5pct"], res["sell_5pct"] = [round(x, 2) for x in tot]
            return res

        prod_out = {}
        for tid in sorted(products, key=lambda t: self.sde.types.get(t, "")):
            q = products[tid]
            if q <= 0:
                continue
            ent = {"quantity": q, "volume": round(q * self.sde.volume(tid), 2), "buy": None, "sell": None}
            if quotes is not None:
                b, s_, _, _ = quote(tid)
                ent["buy"] = round(round(b, 2) * q, 2) if b is not None else None
                ent["sell"] = round(round(s_, 2) * q, 2) if s_ is not None else None
            prod_out[self.sde.types[tid]] = ent

        yields = {}
        for kind in ("ore", "gas", "scrap"):
            if used[kind]:
                yields[kind] = round(min(used[kind]), 4)
            elif cfg is not None:
                yields[kind] = round(self._config_yield(cfg, None, kind), 4)
            else:
                yields[kind] = eff[kind]
        return 201, {
            "inputs": summary(inputs),
            "outputs": summary({t: q for t, q in products.items() if q > 0}),
            "yields": yields,
            "products": prod_out,
        }


    # ---- compression ----
    def _candidate_kind(self, tid):
        gid = self.sde.type_info.get(tid, (0, 0.0, 1))[0]
        cat = self.sde.groups.get(gid, (None, ""))[0]
        if cat == 25:
            return "ore"
        if gid in (711, 4168):
            return "gas"
        return None

    def _variant_index(self):
        """Map ore type_id -> variant key (base/plus5/plus10/plus15)."""
        cached = getattr(self, "_variants", None)
        if cached is not None:
            return cached
        sde = self.sde
        by_group = {}
        for tid in sde.materials:
            if self._candidate_kind(tid) == "ore":
                by_group.setdefault(sde.type_info[tid][0], []).append(tid)

        def strip(name):
            for p in ("Batch Compressed ", "Compressed "):
                if name.startswith(p):
                    return name[len(p):]
            return name

        res = {}
        for gid, tids in by_group.items():
            names = {}
            for t in tids:
                n = sde.types.get(t, "")
                names.setdefault(strip(n), []).append(t)
            bases = {}
            for n, ts in names.items():
                if any(n != o and n.endswith(" " + o) for o in names):
                    continue  # a variant of another ore in this group
                # prefer the uncompressed type as reference
                ts = sorted(ts, key=lambda t: (sde.types.get(t, "") != n, t))
                bases[n] = ts[0]
            # e.g. Dark/Onyx/Obsidian/Jet Ochre: same family, no shared suffix
            fams = {}
            for n, t in bases.items():
                key = (n.split()[-1] if n else "", frozenset(m for m, _ in sde.materials.get(t, [])))
                fams.setdefault(key, []).append(n)
            alias = {}
            for members in fams.values():
                if len(members) > 1:
                    root = min(members, key=lambda n: (sum(q for _, q in sde.materials.get(bases[n], [])), n))
                    for n in members:
                        if n != root:
                            alias[n] = root
            for n in alias:
                bases.pop(n, None)
            for t in tids:
                n = strip(sde.types.get(t, ""))
                base_tid = None
                if n in bases:
                    res[t] = "base"
                    continue
                if n in alias:
                    base_tid = bases[alias[n]]
                best = None
                for bn, bt in bases.items():
                    if base_tid is None and n.endswith(" " + bn) and (best is None or len(bn) > len(best)):
                        best, base_tid = bn, bt
                if base_tid is None:
                    res[t] = "base"
                    continue
                bm = dict(sde.materials.get(base_tid, []))
                mine = dict(sde.materials.get(t, []))
                tb = sum(bm.get(m, 0) for m in mine)
                tm = sum(q for m, q in mine.items() if m in bm)
                ratio = tm / tb if tb > 0 else 1.0
                if ratio < 1.025:
                    res[t] = "base"
                elif ratio < 1.075:
                    res[t] = "plus5"
                elif ratio < 1.125:
                    res[t] = "plus10"
                else:
                    res[t] = "plus15"
        self._variants = res
        return res

    def post_compress(self, body_bytes):
        try:
            body = json.loads(body_bytes.decode("utf-8")) if body_bytes.strip() else None
        except (ValueError, UnicodeDecodeError) as e:
            raise ApiError(400, "INVALID_FORMAT", "Request body must be valid JSON: %s" % e)
        if not isinstance(body, dict):
            raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
        mats_in = body.get("materials")
        if not isinstance(mats_in, dict) or not mats_in:
            raise ApiError(400, "INVALID_FORMAT", "materials must be a non-empty object mapping names to quantities")
        for name, q in mats_in.items():
            if not _is_int(q) or q < 0:
                raise ApiError(400, "INVALID_FORMAT", "Quantity for %s must be a non-negative integer" % name)
        hubs = body.get("hubs")
        valid_hubs = [k for k, _ in HUBS]
        if hubs is None:
            hubs = valid_hubs
        if not isinstance(hubs, list) or not hubs:
            raise ApiError(400, "INVALID_FORMAT", "hubs must be a non-empty list of hub names")
        hub_keys = []
        for h in hubs:
            if not isinstance(h, str) or h.strip().lower() not in valid_hubs:
                raise ApiError(400, "INVALID_FORMAT", "Unknown hub %s; expected one of: %s"
                               % (json.dumps(h), ", ".join(valid_hubs)))
            k = h.strip().lower()
            if k not in hub_keys:
                hub_keys.append(k)
        cpm = body.get("cost_per_m3", 0.0)
        cpm = 0.0 if cpm is None else cpm
        tax = body.get("collateral_tax", 0.0)
        tax = 0.0 if tax is None else tax
        if not _is_num(cpm) or cpm < 0:
            raise ApiError(400, "INVALID_FORMAT", "cost_per_m3 must be a non-negative number")
        if not _is_num(tax) or tax < 0:
            raise ApiError(400, "INVALID_FORMAT", "collateral_tax must be a non-negative number")
        eff = dict(DEFAULT_EFFICIENCY)
        eff_in = body.get("efficiencies")
        if eff_in is not None:
            if not isinstance(eff_in, dict):
                raise ApiError(400, "INVALID_FORMAT", "efficiencies must be an object")
            for k, v in eff_in.items():
                if v is None:
                    continue
                if not _is_num(v) or v < 0 or v > 1:
                    raise ApiError(400, "INVALID_FORMAT", "efficiencies.%s must be a number between 0 and 1" % k)
                eff[k] = float(v)
        variants = {"base": True, "plus5": True, "plus10": True, "plus15": True}
        var_in = body.get("ore_variants")
        if var_in is not None:
            if not isinstance(var_in, dict):
                raise ApiError(400, "INVALID_FORMAT", "ore_variants must be an object")
            for k, v in var_in.items():
                if k not in variants:
                    raise ApiError(400, "INVALID_FORMAT", "Unknown ore variant: %s" % k)
                if v is None:
                    continue
                if not isinstance(v, bool):
                    raise ApiError(400, "INVALID_FORMAT", "ore_variants.%s must be a boolean" % k)
                variants[k] = v

        targets = {}
        unknown = []
        for name, q in mats_in.items():
            tid = self.sde.type_ids_by_name.get(str(name).strip().lower())
            if tid is None:
                unknown.append(name)
            else:
                targets[tid] = targets.get(tid, 0) + q
        if unknown:
            raise ApiError(404, "UNKNOWN_ITEMS", sorted(unknown))

        # ---- market data ----
        hub_orders = []
        per_hub = []
        for k in hub_keys:
            ho = self._hub_orders(k)
            hub_orders.extend(ho)
            per_hub.append(group_by_type(ho))
        by_type = group_by_type(hub_orders)
        filt_cache = {}

        def filtered(tid):
            # Outlier thresholds are applied per hub (each hub's own market),
            # then the selected hubs' orders are pooled.
            if tid not in filt_cache:
                fb_all, fs_all = [], []
                for bt_map in per_hub:
                    buys, sells = bt_map.get(tid, ([], []))
                    _, _, bt, st = thresholds(buys, sells)
                    fb, fs = apply_filter(buys, sells, bt, st)
                    fb_all.extend(fb)
                    fs_all.extend(fs)
                filt_cache[tid] = (fb_all, fs_all)
            return filt_cache[tid]

        vindex = self._variant_index()
        cands = []  # (tid, kind, portion, volume, per_portion_yields{mid: float}, sells)
        for tid, (buys, sells) in by_type.items():
            if not sells:
                continue
            kind = self._candidate_kind(tid)
            if kind is None:
                continue
            mats = self.sde.materials.get(tid)
            if not mats:
                continue
            if kind == "ore" and not variants.get(vindex.get(tid, "base"), False):
                continue
            e = eff.get(kind, 0.0)
            per = {}
            for mid, mq in mats:
                per[mid] = per.get(mid, 0) + mq
            if not any(m in targets and per[m] * e > 0 for m in per):
                continue
            _, fs = filtered(tid)
            fs = sorted((o for o in fs if o.volume_remain > 0), key=lambda o: (o.price, o.order_id))
            if not fs:
                continue
            gid, vol, portion = self.sde.type_info.get(tid, (0, 0.0, 1))
            cands.append((tid, kind, portion, self.sde.volume(tid), per, e, fs))
        positive = {m: q for m, q in targets.items() if q > 0}
        if not cands and positive:
            raise ApiError(404, "NO_CANDIDATES",
                           "No ore or gas with sell orders in the selected hubs yields the requested materials")

        def yield_of(c, p, mid):
            return int(math.floor(p * c[4].get(mid, 0) * c[5] + 1e-9))

        # feasibility with all available volume
        max_p = [sum(o.volume_remain for o in c[6]) // c[2] for c in cands]
        for mid, q in positive.items():
            tot = sum(yield_of(c, mp, mid) for c, mp in zip(cands, max_p))
            if tot < q:
                if not any(c[4].get(mid, 0) * c[5] > 0 for c in cands):
                    raise ApiError(404, "NO_CANDIDATES",
                                   "No ore or gas with sell orders in the selected hubs yields %s"
                                   % self.sde.types[mid])
                raise ApiError(400, "INFEASIBLE",
                               "Cannot meet target of %d %s with available market volume (max %d)"
                               % (q, self.sde.types[mid], tot))

        portions = self._solve_compress(cands, max_p, positive, cpm, tax) if positive else [0] * len(cands)

        # repair any rounding shortfall
        def unit_cost_next(i, p):
            c = cands[i]
            need = (p + 1) * c[2]
            cost = self._fill_cost(c[6], need) - self._fill_cost(c[6], p * c[2])
            return cost * (1 + tax) + c[2] * c[3] * cpm

        for _ in range(100000):
            short = None
            for mid, q in positive.items():
                if sum(yield_of(c, p, mid) for c, p in zip(cands, portions)) < q:
                    short = mid
                    break
            if short is None:
                break
            best = None
            for i, c in enumerate(cands):
                if portions[i] < max_p[i] and c[4].get(short, 0) * c[5] > 0:
                    v = unit_cost_next(i, portions[i]) / (c[4][short] * c[5])
                    if best is None or v < best[0]:
                        best = (v, i)
            if best is None:
                raise ApiError(400, "INFEASIBLE", "Cannot meet targets with available market volume")
            portions[best[1]] += 1

        # local improvement: drop single portions while still feasible
        def feasible(ps):
            return all(sum(yield_of(c, p, mid) for c, p in zip(cands, ps)) >= q
                       for mid, q in positive.items())

        improved = True
        while improved:
            improved = False
            for i in range(len(cands)):
                if portions[i] > 0:
                    portions[i] -= 1
                    if feasible(portions):
                        improved = True
                    else:
                        portions[i] += 1

        # ---- build response ----
        buy_list = {}
        items_cost = 0.0
        total_vol = 0.0
        products = {}
        for c, p in zip(cands, portions):
            if p <= 0:
                continue
            tid, kind, portion, vol, per, e, fs = c
            units = p * portion
            remaining = units
            purchases = {}
            cost = 0.0
            for o in fs:
                if remaining <= 0:
                    break
                take = min(o.volume_remain, remaining)
                remaining -= take
                sname = self.store.station_name(o.location_id)
                pe = purchases.setdefault(sname, [0, 0.0])
                pe[0] += take
                pe[1] += take * o.price
                cost += take * o.price
            v = units * vol
            items_cost += cost
            total_vol += v
            for mid in per:
                y = yield_of(c, p, mid)
                if y > 0:
                    products[mid] = products.get(mid, 0) + y
            buy_list[self.sde.types[tid]] = {
                "quantity": units,
                "cost": round(cost, 2),
                "volume": round(v, 2),
                "category": kind,
                "purchases": {
                    s: {"quantity": q, "total": round(t, 2), "avg_price": round(t / q, 2) if q else 0.0}
                    for s, (q, t) in sorted(purchases.items())
                },
            }
        buy_list = dict(sorted(buy_list.items()))

        price_cache = {}

        def mat_prices(mid):
            # 5% depth over the selected hub stations' books, outliers
            # removed per hub, then pooled.
            if mid not in price_cache:
                price_cache[mid] = self._depth_prices(hub_keys, mid)
            return price_cache[mid]

        shipping = total_vol * cpm
        coll = items_cost * tax
        raw_ship = 0.0
        material_value = 0.0
        excess_value = 0.0
        yields = {}
        all_mids = set(products) | set(targets)
        for mid in sorted(all_mids, key=lambda m: self.sde.types.get(m, "")):
            actual = products.get(mid, 0)
            b5, s5 = mat_prices(mid)
            target = targets.get(mid)
            if target is not None:
                raw_ship += target * self.sde.volume(mid) * cpm
                material_value += target * (s5 or 0.0)
            if target is not None:
                excess = max(actual - target, 0)
            else:
                excess = actual
            excess_value += excess * (s5 or 0.0)
            yields[self.sde.types[mid]] = {
                "target": target,
                "actual": actual,
                "buy": round(actual * b5, 2) if b5 is not None else 0.0,
                "sell": round(actual * s5, 2) if s5 is not None else 0.0,
            }
        return 200, {
            "buy_list": buy_list,
            "total": round(items_cost + shipping + coll, 2),
            "shipping": round(shipping, 2),
            "collateral_tax": round(coll, 2),
            "items": round(items_cost, 2),
            # shipping the raw materials also incurs collateral on their value
            "raw_ship": round(raw_ship + material_value * tax, 2),
            "material_value": round(material_value, 2),
            "excess_value": round(excess_value, 2),
            "yields": yields,
        }

    # ---- profit finding ----
    def post_volumes(self, body, params):
        count = self.store.ingest_volumes(body)
        return 200, {"status": "VOLUME_UPDATED", "count": count}

    @staticmethod
    def _json_body(body_bytes):
        try:
            body = json.loads(body_bytes.decode("utf-8")) if body_bytes.strip() else {}
        except (ValueError, UnicodeDecodeError) as e:
            raise ApiError(400, "INVALID_FORMAT", "Request body must be valid JSON: %s" % e)
        if body is None:
            body = {}
        if not isinstance(body, dict):
            raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
        return body

    def _cfg(self, api_key):
        if api_key is None or not api_key.strip():
            return None
        with self.keys_lock:
            cfg = self.api_keys.get(api_key.strip())
        if cfg is None:
            raise RawResponse(401, {"code": "BAD_API_KEY"})
        return cfg

    @staticmethod
    def _hub_key(value, default="jita"):
        if value is None or (isinstance(value, str) and not value.strip()):
            return default
        valid = [k for k, _ in HUBS]
        if isinstance(value, str):
            v = value.strip().lower()
            if v in valid:
                return v
            for k, name in HUBS:
                if v == name.lower():
                    return k
        raise ApiError(400, "INVALID_FORMAT", "hub must be one of Jita, Amarr, Dodixie, Rens, Hek")

    @staticmethod
    def _num(value, name, default, minimum=None, integer=False):
        if value is None:
            return default
        if isinstance(value, str):
            try:
                value = float(value.strip())
            except ValueError:
                raise ApiError(400, "INVALID_FORMAT", "%s must be a number" % name)
        if not _is_num(value) or (isinstance(value, float) and (math.isnan(value) or math.isinf(value))):
            raise ApiError(400, "INVALID_FORMAT", "%s must be a number" % name)
        if integer:
            if float(value) != int(value):
                raise ApiError(400, "INVALID_FORMAT", "%s must be an integer" % name)
            value = int(value)
        if minimum is not None and value < minimum:
            raise ApiError(400, "INVALID_FORMAT", "%s must be >= %s" % (name, minimum))
        return value

    def _sales_tax(self, value, cfg):
        if cfg is not None and cfg.get("sales_tax") is not None:
            return cfg["sales_tax"]
        if cfg is not None and value is None and "accounting" in cfg.get("skills", {}):
            return 0.075 * (1 - 0.11 * cfg["skills"]["accounting"])
        v = self._num(value, "sales_tax", None, minimum=0)
        if v is None:
            return 0.04
        v = _norm_pct(v)
        if v >= 1:
            raise ApiError(400, "INVALID_FORMAT", "sales_tax must be below 100%")
        return v

    def _hub_lid(self, key):
        lid = self.hub_locations.get(key)
        ho = self._hub_orders(key)
        if ho:
            lid = ho[0].location_id
        return lid, ho

    def _hub_region(self, key, ho):
        if ho and ho[0].region_id is not None:
            return ho[0].region_id
        lid = self.hub_locations.get(key)
        st = self.sde.stations.get(lid) if lid is not None else None
        return st[2] if st else None

    def _age_minutes(self, o):
        eff = self.store.effective_ts
        if eff is None:
            return 0.0
        return (eff - o.issued).total_seconds() / 60.0

    def _competition(self, orders, window):
        return sum(1 for o in orders if self._age_minutes(o) <= window)

    # -- reprocess --
    def post_profit_reprocess(self, body_bytes, api_key):
        cfg = self._cfg(api_key)
        body = self._json_body(body_bytes)
        k = self._num(body.get("k"), "k", 5, minimum=0, integer=True)
        hub = self._hub_key(body.get("hub"))
        sort_by = body.get("sort_by") or "profit"
        if sort_by not in ("roi", "profit"):
            raise ApiError(400, "INVALID_FORMAT", "sort_by must be 'roi' or 'profit'")
        tax = self._sales_tax(body.get("sales_tax"), cfg)
        if cfg is not None:
            eff = self._config_yield(cfg, None, "scrap")
        else:
            eff = self._num(body.get("scrap_efficiency"), "scrap_efficiency", DEFAULT_EFFICIENCY["scrap"], minimum=0)
            eff = _norm_pct(eff) if eff > 1 else eff

        _, ho = self._hub_lid(hub)
        by_type = group_by_type(ho)
        books = {}

        def buy_book(mid):
            if mid not in books:
                buys = sorted((o for o in by_type.get(mid, ([], []))[0] if o.volume_remain > 0),
                              key=lambda o: (-o.price, o.order_id))
                books[mid] = _Book(buys)
            return books[mid]

        used = {}  # material -> buy volume already consumed by selected items

        def sell_into(mid, q):
            bk = buy_book(mid)
            off = used.get(mid, 0.0)
            return bk.fill(off + q) - bk.fill(off)

        cands = []
        for tid, (_, sells) in by_type.items():
            name = self.sde.types.get(tid)
            if not name:
                continue
            mats = self.sde.materials.get(tid)
            if not mats or self.sde.reprocess_kind(tid) != "scrap":
                continue
            sells = sorted((o for o in sells if o.volume_remain > 0), key=lambda o: (o.price, o.order_id))
            if not sells:
                continue
            per = {}
            for mid, mq in mats:
                per[mid] = per.get(mid, 0) + mq
            if not any(buy_book(m).total > 0 for m in per):
                continue
            portion = self.sde.type_info.get(tid, (0, 0.0, 1))[2]
            sbook = _Book(sells)
            max_n = int(sbook.total // portion)
            if max_n <= 0:
                continue
            cands.append((name, per, portion, sbook, max_n))

        def evaluate(c):
            name, per, portion, sbook, max_n = c

            def profit(n, exact):
                rev = 0.0
                for mid, mq in per.items():
                    q = n * mq * eff
                    if exact:
                        q = math.floor(q + 1e-9)
                    rev += sell_into(mid, q)
                return rev * (1 - tax) - sbook.fill(n * portion) * (1 + tax), rev

            lo, hi = 0, max_n  # largest n with positive marginal profit (smoothed)
            while lo < hi:
                mid_n = (lo + hi + 1) // 2
                if profit(mid_n, False)[0] - profit(mid_n - 1, False)[0] > 1e-9:
                    lo = mid_n
                else:
                    hi = mid_n - 1
            best = None
            for cand in range(max(lo - 2, 1), min(lo + 2, max_n) + 1):
                p, _ = profit(cand, True)
                if best is None or p > best[0] + 1e-9:
                    best = (p, cand)
            if best is None or best[0] <= 1e-9:
                return None
            n = best[1]
            units = n * portion
            cost = sbook.fill(units)
            p, value = profit(n, True)
            return {
                "item": name,
                "quantity": units,
                "cost": cost,
                "value": value,
                "profit": p,
                "roi": p / cost * 100 if cost > 0 else 0.0,
                "max_price": sbook.last_price(units),
                "_n": n,
            }

        # Greedy selection: buy orders consumed by one selected item are no
        # longer available to the next ones.
        results = []
        while cands and len(results) < k:
            evaluated = []
            for c in cands:
                r = evaluate(c)
                if r is not None:
                    evaluated.append((r, c))
            if not evaluated:
                break
            evaluated.sort(key=lambda rc: (-rc[0][sort_by], rc[0]["item"]))
            r, c = evaluated[0]
            results.append(r)
            for mid, mq in c[1].items():
                used[mid] = used.get(mid, 0.0) + math.floor(r["_n"] * mq * eff + 1e-9)
            cands = [cc for _, cc in evaluated[1:]]
        for r in results:
            r.pop("_n", None)
        items = [{key: (round(v, 2) if isinstance(v, float) else v) for key, v in r.items()} for r in results]
        return 200, {
            "cost": round(sum((r["cost"] for r in results), 0.0), 2),
            "revenue": round(sum((r["value"] for r in results), 0.0), 2),
            "profit": round(sum((r["profit"] for r in results), 0.0), 2),
            "items": items,
        }

    # -- haul --
    def get_profit_haul(self, params, api_key):
        cfg = self._cfg(api_key)
        hub = self._hub_key(params.get("hub"))
        cap = params.get("capacity")
        capacity = self._num(cap if cap not in (None, "") else None, "capacity", float("inf"), minimum=0)
        shipping = self._num(params.get("shipping") or None, "shipping", 350.0, minimum=0)
        max_jumps = self._num(params.get("max_jumps") or None, "max_jumps", 5, minimum=0, integer=True)
        min_margin = self._num(params.get("margin") or None, "margin", 20.0)
        inc = (params.get("include_hubs") or "false").strip().lower()
        if inc not in ("true", "false", "1", "0", "yes", "no"):
            raise ApiError(400, "INVALID_FORMAT", "include_hubs must be true or false")
        include_hubs = inc in ("true", "1", "yes")
        daily_value = self._num(params.get("daily_value") or None, "daily_value", 1e9)
        optimize = (params.get("optimize") or "m3").strip().lower()
        if optimize not in ("m3", "roi", "profit"):
            raise ApiError(400, "INVALID_FORMAT", "optimize must be one of m3, roi, profit")
        tax = self._sales_tax(params.get("sales_tax") or None, cfg)

        hub_lid, ho = self._hub_lid(hub)
        region = self._hub_region(hub, ho)
        hub_sys = None
        if hub_lid in self.sde.stations:
            hub_sys = self.sde.stations[hub_lid][1]
        elif ho:
            hub_sys = ho[0].system_id
        in_range = self.sde.systems_within(hub_sys, max_jumps) if hub_sys is not None else {}
        other_hubs = {l for kk, l in self.hub_locations.items() if l is not None and kk != hub}
        hub_by_type = group_by_type(ho)

        view = self.store.view()
        src = {}
        for lid, orders in view["by_location"].items():
            if lid == hub_lid or (not include_hubs and lid in other_hubs):
                continue
            for o in orders:
                if o.is_buy or o.volume_remain <= 0 or o.system_id not in in_range:
                    continue
                src.setdefault(o.type_id, []).append(o)

        lots = []
        sell_prices = {}
        for tid, orders in src.items():
            name = self.sde.types.get(tid)
            if not name:
                continue
            hbuys, hsells = hub_by_type.get(tid, ([], []))
            cands = []
            if hsells:
                cands.append(undercut(min(o.price for o in hsells)))
            if hbuys:
                cands.append(max(o.price for o in hbuys))
            if not cands:
                continue
            sp = max(cands)
            if self.store.daily_stats(region, tid)[0] < daily_value:
                continue
            vol = self.sde.volume(tid)
            net_sell = sp * (1 - tax)
            for o in orders:
                net_cost = o.price * (1 + tax)
                unit_profit = net_sell - net_cost - vol * shipping
                # margin after sales tax, relative to the purchase price
                margin = (net_sell - net_cost) / o.price * 100 if o.price > 0 else float("inf")
                if unit_profit <= 0 or margin < min_margin:
                    continue
                if optimize == "m3":
                    metric = unit_profit / vol if vol > 0 else float("inf")
                elif optimize == "roi":
                    metric = unit_profit / (net_cost + vol * shipping)
                else:
                    metric = unit_profit
                lots.append((-metric, name, o.price, o.order_id, tid, o, vol))
                sell_prices[tid] = sp
        lots.sort(key=lambda x: x[:4])

        remaining = capacity
        bought = {}  # tid -> qty
        purchases = {}  # station -> {item: [qty, total]}
        cost = 0.0
        total_vol = 0.0
        for _, name, price, _, tid, o, vol in lots:
            if vol > 0:
                if remaining == float("inf"):
                    q = o.volume_remain
                else:
                    q = min(o.volume_remain, int(math.floor(remaining / vol + 1e-9)))
            else:
                q = o.volume_remain
            if q <= 0:
                continue
            remaining -= q * vol
            total_vol += q * vol
            cost += q * price
            bought[tid] = bought.get(tid, 0) + q
            st = purchases.setdefault(self.store.station_name(o.location_id), {})
            e = st.setdefault(name, [0, 0.0])
            e[0] += q
            e[1] += q * price

        revenue = 0.0
        sales = {}
        for tid in sorted(bought, key=lambda t: self.sde.types[t]):
            q = bought[tid]
            sp = sell_prices[tid]
            revenue += sp * q
            hsells = hub_by_type.get(tid, ([], []))[1]
            sales[self.sde.types[tid]] = {
                "sell_price": round(sp, 2),
                "total": q,
                "volume": round(q * self.sde.volume(tid), 2),
                "revenue": round(float(sp * q), 2),
                "competition": {
                    "5_minutes": self._competition(hsells, 5),
                    "1_hour": self._competition(hsells, 60),
                    "1_day": self._competition(hsells, 1440),
                },
            }
        profit = revenue * (1 - tax) - cost * (1 + tax) - total_vol * shipping
        return 200, {
            "cost": round(cost, 2),
            "revenue": round(revenue, 2),
            "profit": round(profit, 2),
            "purchases": {
                s: [{"item": n, "quantity": q, "total": round(t, 2)} for n, (q, t) in sorted(items.items())]
                for s, items in sorted(purchases.items())
            },
            "sales": sales,
        }

    # -- station trading --
    def post_profit_trade(self, body_bytes, api_key):
        cfg = self._cfg(api_key)
        body = self._json_body(body_bytes)
        hub = self._hub_key(body.get("hub"))
        min_margin = self._num(body.get("margin"), "margin", 20.0)
        sorting = body.get("sorting_by", body.get("sort_by")) or "ppu"
        if sorting not in ("ppu", "margin", "daily"):
            raise ApiError(400, "INVALID_FORMAT", "sorting_by must be one of ppu, margin, daily")
        k = self._num(body.get("k"), "k", 5, minimum=0, integer=True)
        daily_traded = self._num(body.get("daily_traded"), "daily_traded", 100e6)
        daily_volume = self._num(body.get("daily_volume"), "daily_volume", 5.0)
        window = self._num(body.get("competition_window"), "competition_window", 1440, minimum=0)
        max_bc = self._num(body.get("buy_competition"), "buy_competition", 3, minimum=0)
        max_sc = self._num(body.get("sell_competition"), "sell_competition", 3, minimum=0)
        tax = self._sales_tax(body.get("sales_tax"), cfg)

        _, ho = self._hub_lid(hub)
        region = self._hub_region(hub, ho)
        rows = []
        for tid, (buys, sells) in group_by_type(ho).items():
            name = self.sde.types.get(tid)
            if not name or not buys or not sells:
                continue
            bp = overbid(max(o.price for o in buys))
            sp = undercut(min(o.price for o in sells))
            if sp <= bp:
                continue
            # margin excludes tax (markup over the buy price); ppu has the
            # sales tax paid on both the buy and the sell removed.
            margin = (sp - bp) / bp * 100 if bp > 0 else float("inf")
            ppu = float((sp - bp) - tax * (sp + bp))
            if margin < min_margin or ppu <= 0:
                continue
            value, volume = self.store.daily_stats(region, tid)
            if value < daily_traded or volume < daily_volume:
                continue
            bc = float(self._competition(buys, window))
            sc = float(self._competition(sells, window))
            if bc > max_bc or sc > max_sc:
                continue
            rows.append((name, {
                "margin": margin,
                "value": value,
                "volume": volume,
                "ppu": ppu,
                "buy_competition": bc,
                "sell_competition": sc,
                "buy_price": bp,
                "sell_price": sp,
                "daily_profit": volume * 0.10 * ppu * (1 - tax),
            }))
        key = {"ppu": "ppu", "margin": "margin", "daily": "daily_profit"}[sorting]
        rows.sort(key=lambda r: (-r[1][key], r[0]))
        out = {}
        for name, r in rows[:k]:
            out[name] = {kk: (round(v, 2) if isinstance(v, float) else v) for kk, v in r.items()}
        return 200, out

    @staticmethod
    def _fill_cost(orders, units):
        cost = 0.0
        for o in orders:
            if units <= 0:
                break
            take = min(o.volume_remain, units)
            units -= take
            cost += take * o.price
        return cost

    def _solve_compress(self, cands, max_p, targets, cpm, tax):
        """MILP: integer portions per candidate, continuous fills per order."""
        import numpy as np
        from scipy.optimize import milp, LinearConstraint, Bounds
        from scipy.sparse import lil_matrix

        n_c = len(cands)
        order_idx = []  # (cand index, order)
        for i, c in enumerate(cands):
            for o in c[6]:
                order_idx.append((i, o))
        n = n_c + len(order_idx)
        cost = np.zeros(n)
        lb = np.zeros(n)
        ub = np.zeros(n)
        integrality = np.zeros(n)
        for i, c in enumerate(cands):
            ub[i] = max_p[i]
            integrality[i] = 1
            cost[i] = c[2] * c[3] * cpm  # shipping per portion
        for j, (i, o) in enumerate(order_idx):
            portion = cands[i][2]
            ub[n_c + j] = o.volume_remain / portion
            cost[n_c + j] = o.price * portion * (1 + tax)
        mids = list(targets)
        A = lil_matrix((n_c + len(mids), n))
        lo = np.zeros(n_c + len(mids))
        hi = np.zeros(n_c + len(mids))
        for i in range(n_c):
            A[i, i] = -1.0
        for j, (i, o) in enumerate(order_idx):
            A[i, n_c + j] = 1.0
        hi[:n_c] = np.inf
        for r, mid in enumerate(mids):
            row = n_c + r
            for i, c in enumerate(cands):
                v = c[4].get(mid, 0) * c[5]
                if v > 0:
                    A[row, i] = v
            lo[row] = targets[mid]
            hi[row] = np.inf
        res = milp(cost, constraints=[LinearConstraint(A.tocsr(), lo, hi)],
                   integrality=integrality, bounds=Bounds(lb, ub),
                   options={"time_limit": 30, "mip_rel_gap": 1e-9, "disp": False})
        if res.x is None:
            if res.status == 2:
                raise ApiError(400, "INFEASIBLE", "Cannot meet targets with available market volume")
            # fall back to LP relaxation rounded up
            res = milp(cost, constraints=[LinearConstraint(A.tocsr(), lo, hi)],
                       bounds=Bounds(lb, ub), options={"time_limit": 30, "disp": False})
            if res.x is None:
                raise ApiError(400, "INFEASIBLE", "Cannot meet targets with available market volume")
            return [min(int(math.ceil(res.x[i] - 1e-6)), max_p[i]) for i in range(n_c)]
        return [min(max(int(round(res.x[i])), 0), max_p[i]) for i in range(n_c)]


class _Book:
    """Sorted order book with prefix sums for fast (fractional) fills."""

    def __init__(self, orders):
        self.prices = [o.price for o in orders]
        self.cum_vol = []
        self.cum_val = []
        v = val = 0.0
        for o in orders:
            v += o.volume_remain
            val += o.volume_remain * o.price
            self.cum_vol.append(v)
            self.cum_val.append(val)
        self.total = v

    def fill(self, q):
        if q <= 0 or not self.prices:
            return 0.0
        q = min(q, self.total)
        i = bisect.bisect_left(self.cum_vol, q)
        if i >= len(self.prices):
            return self.cum_val[-1]
        prev_v = self.cum_vol[i - 1] if i > 0 else 0.0
        prev_val = self.cum_val[i - 1] if i > 0 else 0.0
        return prev_val + (q - prev_v) * self.prices[i]

    def last_price(self, q):
        if not self.prices:
            return None
        i = bisect.bisect_left(self.cum_vol, q)
        return self.prices[min(i, len(self.prices) - 1)]


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _send(self, status, payload):
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _params(self, parsed):
            q = parse_qs(parsed.query, keep_blank_values=True)
            params = {k: v[-1] for k, v in q.items()}
            # header fallbacks
            for name in ("market", "mode", "location_id"):
                if name not in params:
                    for hname in (name, "x-" + name, name.replace("_", "-"), "x-" + name.replace("_", "-")):
                        hv = self.headers.get(hname)
                        if hv is not None:
                            params[name] = hv
                            break
            return params

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length > 0 else b""

        def _dispatch(self, method):
            try:
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                params = self._params(parsed)
                body = self._body() if method == "POST" else b""
                parts = [p for p in path.split("/") if p]
                if method == "POST" and path == "/v1/prices":
                    status, payload = app.post_prices(body, params)
                elif method == "POST" and path == "/v1/stations":
                    status, payload = app.post_stations(body, params)
                elif method == "POST" and path == "/v1/config":
                    status, payload = app.post_config(body)
                elif method == "POST" and path == "/v1/reprocess":
                    status, payload = app.post_reprocess(body, self.headers.get("X-API-Key"))
                elif method == "POST" and path == "/v1/compress":
                    status, payload = app.post_compress(body)
                elif method == "POST" and path == "/v1/volumes":
                    status, payload = app.post_volumes(body, params)
                elif method == "POST" and path == "/v1/profit/reprocess":
                    status, payload = app.post_profit_reprocess(body, self.headers.get("X-API-Key"))
                elif method == "GET" and path == "/v1/profit/haul":
                    status, payload = app.get_profit_haul(params, self.headers.get("X-API-Key"))
                elif method == "POST" and path == "/v1/profit/trade":
                    status, payload = app.post_profit_trade(body, self.headers.get("X-API-Key"))
                elif method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "market"]:
                    status, payload = app.get_region(parts[2], params)
                elif method == "GET" and len(parts) == 4 and parts[:2] == ["v1", "market"]:
                    status, payload = app.get_region_type(parts[2], parts[3])
                elif method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "hub-compare"]:
                    status, payload = app.get_hub_compare(parts[2])
                else:
                    status, payload = 404, {"error": "NOT_FOUND", "details": "No route for %s %s" % (method, path)}
            except RawResponse as e:
                status, payload = e.status, e.payload
            except ApiError as e:
                status, payload = e.status, {"error": e.error, "details": e.details}
            except Exception as e:  # pragma: no cover
                status, payload = 500, {"error": "INTERNAL_ERROR", "details": str(e)}
            self._send(status, payload)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


def main():
    ap = argparse.ArgumentParser(description="Market tools API")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--address", default="127.0.0.1")
    ap.add_argument("--sde", required=True)
    args = ap.parse_args()
    sde = SDE(args.sde)
    app = App(sde)
    server = ThreadingHTTPServer((args.address, args.port), make_handler(app))
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
