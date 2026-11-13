#!/usr/bin/env python3
"""Market tooling API server (stdlib only)."""
import argparse
import bz2
import csv
import gzip
import io
import json
import os
import re
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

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


class ApiError(Exception):
    def __init__(self, status, error, details):
        super().__init__(details)
        self.status = status
        self.error = error
        self.details = details
        self.body = None


class BodyError(ApiError):
    """Error with a fully custom JSON body."""

    def __init__(self, status, body):
        super().__init__(status, body.get("code") or body.get("error"),
                         body.get("message") or body.get("details"))
        self.body = body


# --------------------------------------------------------------------------
# SDE
# --------------------------------------------------------------------------
class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}          # type_id -> name
        self.type_by_name = {}   # lower name -> type_id
        self.regions = {}        # region_id -> name
        self.region_by_name = {}
        self.systems = {}        # system_id -> (name, region_id)
        self.system_by_name = {}  # lower name -> system_id
        self.stations = {}       # station_id -> (name, system_id)
        self.station_by_name = {}
        self.type_info = {}      # type_id -> dict(group, volume, portion, published)
        self.group_info = {}     # group_id -> (category_id, group_name)
        self.materials = {}      # type_id -> [(material_id, qty)]
        self.reproc_skill = {}   # type_id -> skill type id (attribute 790)
        self.ship_volumes = {}   # group name -> packaged volume
        self.reproc_by_name = {}  # lower name -> best type id
        self._load()
        self._load_reprocessing()

    def _rows(self, name):
        for cand in (name + ".csv.bz2", name + ".csv"):
            p = os.path.join(self.path, cand)
            if os.path.exists(p):
                opener = bz2.open if cand.endswith(".bz2") else open
                with opener(p, "rt", encoding="utf-8", newline="") as fh:
                    for row in csv.DictReader(fh):
                        yield row
                return

    def _load(self):
        for r in self._rows("invTypes"):
            try:
                tid = int(r["typeID"])
            except (ValueError, KeyError, TypeError):
                continue
            name = r.get("typeName") or ""
            self.types[tid] = name
            self.type_by_name.setdefault(name.lower(), tid)
        for r in self._rows("mapRegions"):
            try:
                rid = int(r["regionID"])
            except (ValueError, KeyError, TypeError):
                continue
            self.regions[rid] = r["regionName"]
            self.region_by_name[r["regionName"].lower()] = rid
        for r in self._rows("mapSolarSystems"):
            try:
                sid = int(r["solarSystemID"])
                rid = int(r["regionID"])
            except (ValueError, KeyError, TypeError):
                continue
            self.systems[sid] = (r["solarSystemName"], rid)
            self.system_by_name[r["solarSystemName"].lower()] = sid
        for r in self._rows("staStations"):
            try:
                sid = int(r["stationID"])
                sys_id = int(r["solarSystemID"])
            except (ValueError, KeyError, TypeError):
                continue
            self.stations[sid] = (r["stationName"], sys_id)
            self.station_by_name[r["stationName"]] = sid

    def _load_reprocessing(self):
        def fnum(v, default=0.0):
            try:
                return float(v)
            except (TypeError, ValueError):
                return default
        for r in self._rows("invTypes"):
            try:
                tid = int(r["typeID"])
            except (ValueError, KeyError, TypeError):
                continue
            try:
                gid = int(r.get("groupID"))
            except (ValueError, TypeError):
                gid = None
            portion = int(fnum(r.get("portionSize"), 1)) or 1
            self.type_info[tid] = {
                "group": gid,
                "volume": fnum(r.get("volume")),
                "portion": max(portion, 1),
                "published": r.get("published") in ("1", "True", "true"),
            }
        for r in self._rows("invGroups"):
            try:
                gid = int(r["groupID"])
                cid = int(r["categoryID"])
            except (ValueError, KeyError, TypeError):
                continue
            self.group_info[gid] = (cid, r.get("groupName") or "")
        for r in self._rows("invTypeMaterials"):
            try:
                tid = int(r["typeID"])
                mid = int(r["materialTypeID"])
                q = int(r["quantity"])
            except (ValueError, KeyError, TypeError):
                continue
            if q > 0:
                self.materials.setdefault(tid, []).append((mid, q))
        for r in self._rows("dgmTypeAttributes"):
            if r.get("attributeID") != "790":
                continue
            try:
                tid = int(r["typeID"])
            except (ValueError, TypeError):
                continue
            v = r.get("valueFloat")
            if v in (None, "", "None"):
                v = r.get("valueInt")
            try:
                self.reproc_skill[tid] = int(float(v))
            except (TypeError, ValueError):
                pass
        yp = os.path.join(self.path, "ship_volumes.yaml")
        if os.path.exists(yp):
            with open(yp, encoding="utf-8") as fh:
                for line in fh:
                    line = line.split("#", 1)[0].rstrip()
                    if ":" not in line:
                        continue
                    k, v = line.rsplit(":", 1)
                    k = k.strip().strip("'\"")
                    try:
                        self.ship_volumes[k] = float(v.strip().strip("'\""))
                    except ValueError:
                        continue
        # name lookup preferring published types, then ones with materials
        best = {}
        for tid, name in self.types.items():
            info = self.type_info.get(tid, {})
            rank = (0 if info.get("published") else 1,
                    0 if tid in self.materials else 1, tid)
            key = name.lower()
            if key not in best or rank < best[key][0]:
                best[key] = (rank, tid)
        self.reproc_by_name = {k: v[1] for k, v in best.items()}

    def category(self, tid):
        info = self.type_info.get(tid)
        if not info:
            return None
        g = self.group_info.get(info["group"])
        return g[0] if g else None

    def group_name(self, tid):
        info = self.type_info.get(tid)
        if not info:
            return ""
        g = self.group_info.get(info["group"])
        return g[1] if g else ""

    def reproc_class(self, tid):
        gname = self.group_name(tid).lower()
        if gname in ("harvestable cloud", "compressed gas") or \
                "gas" in gname and self.category(tid) in (2, 25):
            return "gas"
        if self.category(tid) == 25:
            return "ore"
        return "scrap"

    def unit_volume(self, tid):
        if self.category(tid) == 6:
            v = self.ship_volumes.get(self.group_name(tid))
            if v is not None:
                return v
        info = self.type_info.get(tid)
        return info["volume"] if info else 0.0


# --------------------------------------------------------------------------
# Parsing helpers
# --------------------------------------------------------------------------
def parse_bool(v):
    s = str(v).strip().lower()
    if s in ("true", "t", "1", "yes", "y"):
        return True
    if s in ("false", "f", "0", "no", "n"):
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


def parse_iso(v):
    s = str(v).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # Python 3.9 fromisoformat is strict about fractional digits
    m = re.match(r"^(.*T\d{2}:\d{2}:\d{2})\.(\d+)(.*)$", s)
    if m:
        frac = (m.group(2) + "000000")[:6]
        s = "%s.%s%s" % (m.group(1), frac, m.group(3))
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def read_gz_csv(body, expected):
    if not body:
        raise ApiError(400, "INVALID_FORMAT", "Empty request body")
    try:
        raw = gzip.decompress(body)
    except Exception as e:  # noqa: BLE001
        raise ApiError(400, "INVALID_FORMAT",
                       "Failed to decompress gzip payload: %s" % e)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ApiError(400, "INVALID_FORMAT", "Payload is not UTF-8: %s" % e)
    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        header = next(reader, None)
        if header is None:
            raise ApiError(400, "INVALID_FORMAT", "CSV payload has no header")
        header = [h.strip() for h in header]
        if sorted(header) != sorted(expected):
            missing = [c for c in expected if c not in header]
            extra = [c for c in header if c not in expected]
            raise ApiError(
                400, "INVALID_FORMAT",
                "CSV columns do not match schema. Missing: %s; unexpected: %s; "
                "expected columns: %s" % (missing, extra, expected))
        rows = []
        for lineno, rec in enumerate(reader, start=2):
            if not rec or all(not c.strip() for c in rec):
                continue
            if len(rec) != len(header):
                raise ApiError(
                    400, "INVALID_FORMAT",
                    "Row %d has %d fields, expected %d"
                    % (lineno, len(rec), len(header)))
            rows.append((lineno, dict(zip(header, rec))))
        return rows
    except csv.Error as e:
        raise ApiError(400, "INVALID_FORMAT", "CSV parse error: %s" % e)


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
class Order:
    __slots__ = ("order_id", "duration", "is_buy", "issued", "location_id",
                 "min_volume", "price", "range", "system_id", "type_id",
                 "volume_remain", "volume_total")


def parse_order(lineno, r):
    o = Order()
    try:
        o.order_id = parse_int(r["order_id"])
        o.duration = parse_int(r["duration"])
        o.is_buy = parse_bool(r["is_buy_order"])
        o.issued = parse_iso(r["issued"])
        o.location_id = parse_int(r["location_id"])
        o.min_volume = parse_int(r["min_volume"])
        o.price = float(r["price"])
        o.range = r["range"]
        o.system_id = parse_int(r["system_id"])
        o.type_id = parse_int(r["type_id"])
        o.volume_remain = parse_int(r["volume_remain"])
        o.volume_total = parse_int(r["volume_total"])
    except (ValueError, TypeError) as e:
        raise ApiError(400, "INVALID_FORMAT",
                       "Invalid value on row %d: %s" % (lineno, e))
    return o


class State:
    def __init__(self, sde):
        self.sde = sde
        self.lock = threading.RLock()
        self.books = {}            # market -> {order_id: Order}
        self.custom_stations = {}  # location_id -> (name, type, system_id)
        self.api_keys = {}         # key -> config dict
        self._cache = None
        self.effective_ts = None   # datetime of latest issued order
        self.history = {}          # (region_id, type_id) -> {date: (avg, vol)}
        self.history_dates = set()

    def all_orders(self):
        with self.lock:
            if self._cache is not None:
                return self._cache
            merged = {}
            for book in self.books.values():
                for oid, o in book.items():
                    cur = merged.get(oid)
                    if cur is None or o.issued >= cur.issued:
                        merged[oid] = o
            self._cache = list(merged.values())
            return self._cache

    def station_name(self, loc):
        if loc in self.custom_stations:
            return self.custom_stations[loc][0]
        st = self.sde.stations.get(loc)
        if st:
            return st[0]
        return str(loc)

    def location_for_name(self, name):
        sid = self.sde.station_by_name.get(name)
        if sid is not None:
            return sid
        for loc, (n, _t, _s) in self.custom_stations.items():
            if n == name:
                return loc
        return None

    def region_of(self, o):
        s = self.sde.systems.get(o.system_id)
        if s:
            return s[1]
        st = self.sde.stations.get(o.location_id)
        if st and st[1] in self.sde.systems:
            return self.sde.systems[st[1]][1]
        cs = self.custom_stations.get(o.location_id)
        if cs and cs[2] in self.sde.systems:
            return self.sde.systems[cs[2]][1]
        return None


# --------------------------------------------------------------------------
# Computations
# --------------------------------------------------------------------------
def r2(v):
    return None if v is None else round(v, 2)


def five_pct(orders, is_buy):
    """Volume-weighted average of the best 5% of volume."""
    total = sum(o.volume_remain for o in orders)
    if total <= 0:
        return None
    ordered = sorted(orders, key=lambda o: -o.price if is_buy else o.price)
    target = total * 0.05
    acc = 0.0
    value = 0.0
    for o in ordered:
        take = min(o.volume_remain, target - acc)
        if take <= 0:
            break
        acc += take
        value += take * o.price
        if acc >= target:
            break
    if acc <= 0:
        return None
    return value / acc


def thresholds(ref_buys, ref_sells):
    buy_t = max(o.price for o in ref_buys) * 0.1 if ref_buys else None
    sell_t = min(o.price for o in ref_sells) * 10 if ref_sells else None
    return buy_t, sell_t


def apply_filter(buys, sells, buy_t, sell_t):
    fb = [o for o in buys if buy_t is None or o.price >= buy_t]
    fs = [o for o in sells if sell_t is None or o.price <= sell_t]
    return fb, fs


def split_sides(orders):
    buys, sells = [], []
    for o in orders:
        (buys if o.is_buy else sells).append(o)
    return buys, sells


def group_by_type(orders):
    g = {}
    for o in orders:
        g.setdefault(o.type_id, []).append(o)
    return g


def regional_hub(orders):
    counts = {}
    for o in orders:
        if not o.is_buy:
            counts[o.location_id] = counts.get(o.location_id, 0) + 1
    if not counts:
        for o in orders:
            counts[o.location_id] = counts.get(o.location_id, 0) + 1
    if not counts:
        return None
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def filtered_type(orders, hub):
    """Return (buys, sells, buy_t, sell_t, hub_buys, hub_sells) for one type.

    Outlier thresholds are derived from the regional hub's best prices
    (falling back to region-wide best prices if the hub has no orders)."""
    buys, sells = split_sides(orders)
    hb = [o for o in buys if o.location_id == hub]
    hs = [o for o in sells if o.location_id == hub]
    buy_t, sell_t = thresholds(hb or buys, hs or sells)
    fb, fs = apply_filter(buys, sells, buy_t, sell_t)
    return fb, fs, buy_t, sell_t, hb, hs


def best_prices(hb, hs, fb, fs):
    buy = max((o.price for o in (hb or fb)), default=None)
    sell = min((o.price for o in (hs or fs)), default=None)
    return buy, sell


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------
def resolve_region(state, raw):
    sde = state.sde
    try:
        rid = int(raw)
    except ValueError:
        rid = sde.region_by_name.get(raw.lower())
    if rid is None or rid not in sde.regions:
        raise ApiError(404, "UNKNOWN_ITEMS", "Unknown region: %s" % raw)
    return rid


def resolve_type(state, raw):
    sde = state.sde
    raw = str(raw).strip()
    try:
        tid = int(raw)
    except ValueError:
        tid = sde.type_by_name.get(raw.lower())
    if tid is None or tid not in sde.types:
        return None
    return tid


def region_orders(state, rid):
    return [o for o in state.all_orders() if state.region_of(o) == rid]


def handle_prices(state, body, opts):
    market = (opts.get("market") or "jita").strip() or "jita"
    mode = (opts.get("mode") or "replace").strip().lower()
    if mode not in ("replace", "append"):
        raise ApiError(400, "INVALID_FORMAT", "Invalid mode: %s" % mode)
    loc_filter = opts.get("location_id")
    if loc_filter not in (None, ""):
        try:
            loc_filter = int(loc_filter)
        except ValueError:
            raise ApiError(400, "INVALID_FORMAT",
                           "Invalid location_id: %s" % loc_filter)
    else:
        loc_filter = None
    rows = read_gz_csv(body, PRICE_COLUMNS)
    orders = []
    eff_ts = None
    for lineno, r in rows:
        o = parse_order(lineno, r)
        if eff_ts is None or o.issued > eff_ts:
            eff_ts = o.issued
        if loc_filter is not None and o.location_id != loc_filter:
            continue
        orders.append(o)
    with state.lock:
        if eff_ts is not None:
            state.effective_ts = eff_ts
        book = {} if mode == "replace" else dict(state.books.get(market, {}))
        for o in orders:
            cur = book.get(o.order_id)
            if cur is None or o.issued >= cur.issued:
                book[o.order_id] = o
        state.books[market] = book
        state._cache = None
    return 200, {"status": "PRICES_UPDATED", "count": len(orders)}


def system_from_name(state, name):
    m = re.match(r"^\s*(.+?)\s+-\s+", name)
    if m:
        sid = state.sde.system_by_name.get(m.group(1).strip().lower())
        if sid is not None:
            return sid
    parts = name.split(" ")
    for i in range(len(parts), 0, -1):
        sid = state.sde.system_by_name.get(" ".join(parts[:i]).lower())
        if sid is not None:
            return sid
    return None


def handle_stations(state, body):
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
                           "Invalid type on row %d: %r" % (lineno, typ))
        name = r["name"]
        if typ == "Station" and loc in state.sde.stations:
            sys_id = state.sde.stations[loc][1]
        else:
            sys_id = system_from_name(state, name)
        parsed.append((loc, (name, typ, sys_id)))
    with state.lock:
        for loc, v in parsed:
            state.custom_stations[loc] = v
        state._cache = None
    return 200, {"status": "STATIONS_UPDATED", "count": len(parsed)}


def handle_region(state, region_raw, qs):
    rid = resolve_region(state, region_raw)
    type_ids_raw = qs.get("type_ids")
    hubs_raw = qs.get("hubs")
    req_types = None
    if type_ids_raw is not None:
        parts = [p.strip() for p in type_ids_raw.split(",") if p.strip()]
        req_types, unknown = [], []
        for p in parts:
            t = resolve_type(state, p)
            if t is None:
                unknown.append(p)
            else:
                req_types.append(t)
        if unknown:
            raise ApiError(404, "UNKNOWN_ITEMS",
                           "Unknown type ids: %s" % ", ".join(unknown))
    n_hubs = None
    if hubs_raw is not None:
        try:
            n_hubs = int(hubs_raw)
        except ValueError:
            raise ApiError(400, "INVALID_FORMAT", "hubs must be an integer")

    orders = region_orders(state, rid)
    hub = regional_hub(orders)
    groups = group_by_type(orders)

    sell_orders = buy_orders = 0
    sell_value = buy_value = 0.0
    unique = set()
    filtered_sells_all = []
    per_type = {}
    for tid, tos in groups.items():
        res = filtered_type(tos, hub)
        fb, fs = res[0], res[1]
        per_type[tid] = res
        sell_orders += len(fs)
        buy_orders += len(fb)
        sell_value += sum(o.price * o.volume_remain for o in fs)
        buy_value += sum(o.price * o.volume_remain for o in fb)
        if fb or fs:
            unique.add(tid)
        filtered_sells_all.extend(fs)

    out = {
        "name": state.sde.regions[rid],
        "sell_orders": sell_orders,
        "buy_orders": buy_orders,
        "sell_value": round(sell_value / 1e9, 2),
        "buy_value": round(buy_value / 1e9, 2),
        "unique_items": len(unique),
    }
    if req_types is not None:
        types_out = {}
        for tid in req_types:
            name = state.sde.types[tid]
            if tid not in per_type:
                types_out[name] = {"buy": None, "sell": None, "split": None,
                                   "buy_orders": 0, "sell_orders": 0}
                continue
            fb, fs, bt, st, hb, hs = per_type[tid]
            buy, sell = best_prices(hb, hs, fb, fs)
            split = (buy + sell) / 2 if buy is not None and sell is not None \
                else None
            types_out[name] = {
                "buy": r2(buy), "sell": r2(sell), "split": r2(split),
                "buy_orders": len(fb), "sell_orders": len(fs),
            }
        out["types"] = types_out
    if n_hubs is not None:
        stats = {}
        for o in filtered_sells_all:
            s = stats.setdefault(o.location_id, [0, 0.0])
            s[0] += 1
            s[1] += o.price * o.volume_remain
        ranked = sorted(stats.items(), key=lambda kv: (-kv[1][0], kv[0]))
        out["hubs"] = [
            {"station": state.station_name(loc), "orders": c,
             "sell_value": round(v / 1e9, 2)}
            for loc, (c, v) in ranked[:max(n_hubs, 0)]
        ]
    return 200, out


def handle_region_type(state, region_raw, type_raw):
    rid = resolve_region(state, region_raw)
    tid = resolve_type(state, type_raw)
    if tid is None:
        raise ApiError(404, "UNKNOWN_ITEMS", "Unknown type id: %s" % type_raw)
    orders = region_orders(state, rid)
    hub = regional_hub(orders)
    tos = [o for o in orders if o.type_id == tid]
    fb, fs, bt, st, hb, hs = filtered_type(tos, hub)
    buy, sell = best_prices(hb, hs, fb, fs)
    sell5 = five_pct(fs, False)
    buy5 = five_pct(fb, True)
    sell_volume = sum(o.volume_remain for o in fs)
    buy_volume = sum(o.volume_remain for o in fb)
    total_value = sell5 * sell_volume if sell5 is not None else None
    return 200, {
        "name": state.sde.types[tid],
        "buy": r2(buy),
        "sell": r2(sell),
        "buy_5pct": r2(buy5),
        "sell_5pct": r2(sell5),
        "buy_orders": len(fb),
        "sell_orders": len(fs),
        "buy_threshold": r2(bt),
        "sell_threshold": r2(st),
        "buy_volume": buy_volume,
        "sell_volume": sell_volume,
        "total_value": r2(total_value),
    }


def handle_hub_compare(state, type_raw):
    tid = resolve_type(state, type_raw)
    if tid is None:
        raise ApiError(404, "UNKNOWN_ITEMS", "Unknown type id: %s" % type_raw)
    orders = state.all_orders()
    by_loc = {}
    for o in orders:
        by_loc.setdefault(o.location_id, []).append(o)
    out = {}
    for key, station in HUBS:
        loc = state.location_for_name(station)
        hub_orders = by_loc.get(loc) if loc is not None else None
        if not hub_orders:
            continue
        tos = [o for o in hub_orders if o.type_id == tid]
        buys, sells = split_sides(tos)
        bt, st = thresholds(buys, sells)
        fb, fs = apply_filter(buys, sells, bt, st)
        sell = min((o.price for o in fs), default=None)
        buy = max((o.price for o in fb), default=None)
        sell5 = five_pct(fs, False)
        buy5 = five_pct(fb, True)
        sv = sum(o.volume_remain for o in fs) if fs else None
        bv = sum(o.volume_remain for o in fb) if fb else None
        value = sell5 * sv / 1e9 if sell5 is not None and sv else None
        out[key + "_sell"] = r2(sell)
        out[key + "_buy"] = r2(buy)
        out[key + "_sell_volume"] = sv
        out[key + "_buy_volume"] = bv
        out[key + "_value"] = r2(value)
        out[key + "_sell_5pct"] = r2(sell5)
        out[key + "_buy_5pct"] = r2(buy5)
    if not out:
        raise ApiError(404, "NO_PRICE_DATA",
                       "No price data available for any main market hub")
    return 200, out



# --------------------------------------------------------------------------
# Reprocessing
# --------------------------------------------------------------------------
STRUCTURE_SM = {"npc_station": 0.0, "citadel": 0.0, "athanor": 0.02,
                "tatara": 0.055}
RIG_RM = {None: 0, "t1": 1, "t2": 3}
SECURITY_SEC = {"highsec": 0.0, "lowsec": 0.06, "nullsec": 0.12}
IMPLANT_IM = {None: 0.0, "RX-801": 0.01, "RX-802": 0.02, "RX-804": 0.04}
DEFAULT_EFF = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}
HUB_BY_KEY = {k: station for k, station in HUBS}


def invalid_value(path, message, status=404):
    raise BodyError(status, {"code": "INVALID_VALUE", "path": path,
                             "message": message})


def bad_request(path, message):
    raise BodyError(400, {"error": "INVALID_FORMAT", "code": "INVALID_VALUE",
                          "path": path, "message": message,
                          "details": message})


def parse_json_body(body):
    if not body:
        return {}
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        bad_request("", "Invalid JSON body: %s" % e)
    return data


def handle_config(state, body):
    data = parse_json_body(body)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        invalid_value("", "Request body must be a JSON object")
    structure = data.get("structure")
    if structure is None:
        structure = {}
    if not isinstance(structure, dict):
        invalid_value("structure", "structure must be an object")
    stype = structure.get("type")
    if stype is None:
        stype = "npc_station"
    if not isinstance(stype, str) or stype not in STRUCTURE_SM:
        invalid_value("structure.type",
                      "Invalid structure type %r; expected one of %s"
                      % (stype, sorted(STRUCTURE_SM)))
    rig = structure.get("rig")
    if rig is not None and (not isinstance(rig, str) or rig not in RIG_RM):
        invalid_value("structure.rig",
                      "Invalid rig %r; expected null, 't1' or 't2'" % (rig,))
    if stype == "npc_station" and rig is not None:
        invalid_value("structure.rig", "npc_station cannot specify a rig")
    sec = structure.get("security")
    if sec is None:
        sec = "highsec"
    if not isinstance(sec, str) or sec not in SECURITY_SEC:
        invalid_value("structure.security",
                      "Invalid security %r; expected one of %s"
                      % (sec, sorted(SECURITY_SEC)))
    skills_raw = data.get("skills")
    if skills_raw is None:
        skills_raw = {}
    if not isinstance(skills_raw, dict):
        invalid_value("skills", "skills must be an object")
    skills = {}
    for name, lvl in skills_raw.items():
        if lvl is None:
            lvl = 0
        if isinstance(lvl, bool) or not isinstance(lvl, (int, float)) or \
                lvl != int(lvl) or not 0 <= lvl <= 5:
            invalid_value("skills.%s" % name,
                          "Skill level for %r must be an integer 0-5" % name)
        skills[name] = int(lvl)
    implant = data.get("implant")
    if implant is not None and (not isinstance(implant, str)
                                or implant not in IMPLANT_IM):
        invalid_value("implant",
                      "Invalid implant %r; expected null, 'RX-801', 'RX-802' "
                      "or 'RX-804'" % (implant,))
    tax = data.get("sales_tax")
    if tax is not None:
        if isinstance(tax, bool) or not isinstance(tax, (int, float)) or \
                tax < 0:
            invalid_value("sales_tax", "sales_tax must be a non-negative number")
        tax = float(tax)
        if tax > 1:
            tax /= 100.0
    cfg = {"type": stype, "rig": rig, "security": sec, "skills": skills,
           "implant": implant, "sales_tax": tax}
    import secrets
    key = secrets.token_hex(16)
    with state.lock:
        state.api_keys[key] = cfg
    return 201, {"key": key}


def skill_level(skills, name):
    if name in skills:
        return skills[name]
    low = name.lower()
    for k, v in skills.items():
        if k.lower() == low:
            return v
    return 0


class YieldModel:
    """Computes the efficiency multiplier for each type."""

    def __init__(self, sde, efficiency=None, config=None):
        self.sde = sde
        self.eff = efficiency
        self.cfg = config
        self.used = {}
        self._cache = {}

    def _config_pct(self, cls, tid):
        from decimal import Decimal
        cfg = self.cfg
        skills = cfg["skills"]
        if cls == "scrap":
            lvl = skill_level(skills, "Scrapmetal Processing")
            return Decimal(min(50 + lvl, 55))
        op = 0
        if tid is not None:
            sk = self.sde.reproc_skill.get(tid)
            if sk is not None and sk in self.sde.types:
                op = skill_level(skills, self.sde.types[sk])
        val = (50 + RIG_RM[cfg["rig"]]) \
            * (1 + SECURITY_SEC[cfg["security"]]) \
            * (1 + STRUCTURE_SM[cfg["type"]]) \
            * (1 + skill_level(skills, "Reprocessing") * 0.03) \
            * (1 + skill_level(skills, "Reprocessing Efficiency") * 0.02) \
            * (1 + op * 0.02) \
            * (1 + IMPLANT_IM[cfg["implant"]])
        return Decimal(str(round(val + 1e-12, 2)))

    def multiplier(self, tid):
        """Return Decimal multiplier (0-1) for type."""
        from decimal import Decimal
        if tid in self._cache:
            m = self._cache[tid]
        else:
            cls = self.sde.reproc_class(tid)
            if self.cfg is not None:
                m = (cls, self._config_pct(cls, tid) / 100)
            else:
                m = (cls, Decimal(str(self.eff[cls])))
            self._cache[tid] = m
        cls, mult = m
        cur = self.used.get(cls)
        if cur is None or mult < cur:
            self.used[cls] = mult
        return mult

    def report(self):
        from decimal import Decimal
        out = {}
        for cls in ("ore", "gas", "scrap"):
            if cls in self.used:
                v = self.used[cls]
            elif self.cfg is not None:
                v = self._config_pct(cls, None) / 100
            else:
                v = Decimal(str(self.eff[cls]))
            out[cls] = float(v)
        return out


def reprocess_once(sde, model, tid, qty):
    """Return (outputs dict, leftover qty) for reprocessing qty of tid."""
    mats = sde.materials.get(tid)
    if not mats:
        return {}, qty
    portion = sde.type_info.get(tid, {}).get("portion", 1) or 1
    portions = qty // portion
    if portions <= 0:
        return {}, qty
    mult = model.multiplier(tid)
    out = {}
    base = {}
    for mid, q in mats:
        base[mid] = base.get(mid, 0) + q * portions
    for mid, total in base.items():
        n = int(total * mult)  # Decimal -> floor for positives
        if n > 0:
            out[mid] = out.get(mid, 0) + n
    return out, qty - portions * portion


def can_reprocess(sde, tid, qty):
    if not sde.materials.get(tid):
        return False
    portion = sde.type_info.get(tid, {}).get("portion", 1) or 1
    return qty >= portion


def descendants(sde, tid, memo):
    if tid in memo:
        return memo[tid]
    memo[tid] = set()  # cycle guard
    acc = set()
    for mid, _q in sde.materials.get(tid, []):
        acc.add(mid)
        acc |= descendants(sde, mid, memo)
    memo[tid] = acc
    return acc


def run_reprocess(sde, model, items, drill_down):
    pool = {}
    if not drill_down:
        for tid, qty in items.items():
            out, left = reprocess_once(sde, model, tid, qty)
            if left:
                pool[tid] = pool.get(tid, 0) + left
            for mid, n in out.items():
                pool[mid] = pool.get(mid, 0) + n
        return pool
    pool = dict(items)
    done = set()  # (tid) leftovers that cannot be processed further
    memo = {}
    guard = 0
    while guard < 100000:
        guard += 1
        cands = [t for t, q in pool.items() if can_reprocess(sde, t, q)]
        if not cands:
            break
        # pick a candidate that no other candidate can produce
        chosen = None
        for t in sorted(cands):
            if not any(t in descendants(sde, o, memo)
                       for o in cands if o != t):
                chosen = t
                break
        if chosen is None:
            chosen = sorted(cands)[0]
        qty = pool.pop(chosen)
        out, left = reprocess_once(sde, model, chosen, qty)
        if left:
            done.add(chosen)
        for mid, n in out.items():
            pool[mid] = pool.get(mid, 0) + n
        if left:
            pool[chosen] = pool.get(chosen, 0) + left
    return pool


def hub_pricer(state, market):
    """Return a function tid -> (buy, sell, buy5, sell5) or None."""
    if market is None:
        return None
    station = HUB_BY_KEY.get(str(market).strip().lower())
    if station is None:
        return None
    loc = state.location_for_name(station)
    if loc is None:
        return None
    hub_orders = [o for o in state.all_orders() if o.location_id == loc]
    if not hub_orders:
        return None
    groups = group_by_type(hub_orders)
    cache = {}

    def price(tid):
        if tid in cache:
            return cache[tid]
        tos = groups.get(tid, [])
        buys, sells = split_sides(tos)
        bt, st = thresholds(buys, sells)
        fb, fs = apply_filter(buys, sells, bt, st)
        res = (max((o.price for o in fb), default=None),
               min((o.price for o in fs), default=None),
               five_pct(fb, True), five_pct(fs, False))
        cache[tid] = res
        return res
    return price


def summarize(sde, pricer, items):
    vol = 0.0
    totals = [0.0, 0.0, 0.0, 0.0]
    for tid, qty in items.items():
        vol += qty * sde.unit_volume(tid)
        if pricer is not None:
            for i, p in enumerate(pricer(tid)):
                if p is not None:
                    totals[i] += p * qty
    out = {"volume": round(vol, 2)}
    for i, k in enumerate(("buy", "sell", "buy_5pct", "sell_5pct")):
        out[k] = round(totals[i], 2) if pricer is not None else None
    return out


def handle_reprocess(state, body, api_key):
    sde = state.sde
    config = None
    if api_key is not None and api_key.strip():
        with state.lock:
            config = state.api_keys.get(api_key.strip())
        if config is None:
            raise BodyError(401, {"code": "BAD_API_KEY"})
    data = parse_json_body(body)
    if not isinstance(data, dict):
        bad_request("", "Request body must be a JSON object")
    items_raw = data.get("items")
    if not isinstance(items_raw, dict):
        bad_request("items", "items must be an object of name -> quantity")
    for name, qty in items_raw.items():
        if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            bad_request("items.%s" % name,
                        "Quantity for %r must be a positive integer" % name)
    eff_raw = data.get("efficiency")
    if eff_raw is None:
        eff_raw = {}
    if not isinstance(eff_raw, dict):
        bad_request("efficiency", "efficiency must be an object")
    eff = dict(DEFAULT_EFF)
    for k in ("ore", "gas", "scrap"):
        v = eff_raw.get(k)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or \
                not 0 <= v <= 1:
            bad_request("efficiency.%s" % k,
                        "efficiency.%s must be a number between 0 and 1" % k)
        eff[k] = v
    drill = data.get("drill_down")
    if drill is None:
        drill = False
    if not isinstance(drill, bool):
        bad_request("drill_down", "drill_down must be a boolean")
    market = data["market"] if "market" in data else "Jita"
    if market is not None:
        if not isinstance(market, str) or \
                market.strip().lower() not in HUB_BY_KEY:
            bad_request("market", "Invalid market %r" % (market,))

    items = {}
    unknown = []
    for name, qty in items_raw.items():
        tid = sde.reproc_by_name.get(str(name).strip().lower())
        if tid is None:
            unknown.append(name)
            continue
        items[tid] = items.get(tid, 0) + qty
    if unknown:
        raise BodyError(404, {"error": "UNKNOWN_ITEMS",
                              "details": sorted(unknown)})

    model = YieldModel(sde, efficiency=eff, config=config)
    pool = run_reprocess(sde, model, items, drill)
    pool = {t: q for t, q in pool.items() if q > 0}
    pricer = hub_pricer(state, market)

    products = {}
    for tid in sorted(pool, key=lambda t: sde.types.get(t, "")):
        qty = pool[tid]
        entry = {"quantity": qty,
                 "volume": round(qty * sde.unit_volume(tid), 2),
                 "buy": None, "sell": None}
        if pricer is not None:
            b, s_, _b5, _s5 = pricer(tid)
            entry["buy"] = round(b * qty, 2) if b is not None else None
            entry["sell"] = round(s_ * qty, 2) if s_ is not None else None
        products[sde.types.get(tid, str(tid))] = entry
    return 201, {
        "inputs": summarize(sde, pricer, items),
        "outputs": summarize(sde, pricer, pool),
        "yields": model.report(),
        "products": products,
    }


# --------------------------------------------------------------------------
# Compression optimizer
# --------------------------------------------------------------------------
VARIANT_KEYS = ("base", "plus5", "plus10", "plus15")


def _strip_compressed(name):
    for p in ("Batch Compressed ", "Compressed "):
        if name.startswith(p):
            return name[len(p):]
    return name


def ore_variants(sde):
    """Return dict tid -> variant key for every ore/gas type with materials."""
    cached = getattr(sde, "_variant_cache", None)
    if cached is not None:
        return cached
    by_group = {}
    for tid, info in sde.type_info.items():
        if tid not in sde.materials:
            continue
        if sde.reproc_class(tid) not in ("ore", "gas"):
            continue
        by_group.setdefault(info["group"], []).append(tid)
    out = {}
    for gid, tids in by_group.items():
        gname = (sde.group_info.get(gid) or (None, ""))[1]
        stripped = {}
        for t in tids:
            stripped.setdefault(_strip_compressed(sde.types.get(t, "")), t)
        for t in tids:
            if sde.reproc_class(t) == "gas":
                out[t] = "base"
                continue
            n = _strip_compressed(sde.types.get(t, ""))
            base = None
            for b in stripped:
                if b != n and n.endswith(" " + b):
                    if base is None or len(b) > len(base):
                        base = b
            if base is None and n != gname and gname in stripped:
                base = gname
            if base is None:
                out[t] = "base"
                continue
            bsum = sum(q for _m, q in sde.materials[stripped[base]])
            tsum = sum(q for _m, q in sde.materials[t])
            ratio = tsum / bsum if bsum else 1.0
            if ratio <= 1.025:
                out[t] = "base"
            elif ratio <= 1.075:
                out[t] = "plus5"
            elif ratio <= 1.125:
                out[t] = "plus10"
            else:
                out[t] = "plus15"
    sde._variant_cache = out
    return out


def _num(v, path, lo=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        bad_request(path, "%s must be a number" % path)
    if lo is not None and v < lo:
        bad_request(path, "%s must be >= %s" % (path, lo))
    return float(v)


def yield_amount(sde, model, tid, portions, mid):
    from decimal import Decimal
    total = 0
    for m, q in sde.materials.get(tid, []):
        if m == mid:
            total += q
    return int(Decimal(total * portions) * model.multiplier(tid))


def handle_compress(state, body):
    from decimal import Decimal
    sde = state.sde
    data = parse_json_body(body)
    if not isinstance(data, dict):
        bad_request("", "Request body must be a JSON object")
    mats_raw = data.get("materials")
    if not isinstance(mats_raw, dict) or not mats_raw:
        bad_request("materials",
                    "materials must be a non-empty object of name -> quantity")
    for name, qty in mats_raw.items():
        if isinstance(qty, bool) or not isinstance(qty, (int, float)) or \
                qty != int(qty) or qty < 0:
            bad_request("materials.%s" % name,
                        "Quantity for %r must be a non-negative integer" % name)
    hubs_raw = data.get("hubs")
    if hubs_raw is None:
        hubs_raw = ["jita"]
    if isinstance(hubs_raw, str):
        hubs_raw = [hubs_raw]
    if not isinstance(hubs_raw, list) or not hubs_raw:
        bad_request("hubs", "hubs must be a non-empty list of hub names")
    hubs = []
    for h in hubs_raw:
        if not isinstance(h, str) or h.strip().lower() not in HUB_BY_KEY:
            bad_request("hubs", "Unknown hub %r" % (h,))
        k = h.strip().lower()
        if k not in hubs:
            hubs.append(k)
    cost_m3 = data.get("cost_per_m3")
    cost_m3 = 0.0 if cost_m3 is None else _num(cost_m3, "cost_per_m3", 0)
    ctax = data.get("collateral_tax")
    ctax = 0.0 if ctax is None else _num(ctax, "collateral_tax", 0)
    eff_raw = data.get("efficiencies")
    if eff_raw is None:
        eff_raw = data.get("efficiency") or {}
    if not isinstance(eff_raw, dict):
        bad_request("efficiencies", "efficiencies must be an object")
    eff = dict(DEFAULT_EFF)
    for k in ("ore", "gas", "scrap"):
        v = eff_raw.get(k)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or \
                not 0 <= v <= 1:
            bad_request("efficiencies.%s" % k,
                        "efficiencies.%s must be a number between 0 and 1" % k)
        eff[k] = v
    var_raw = data.get("ore_variants")
    if var_raw is None:
        var_raw = {}
    if not isinstance(var_raw, dict):
        bad_request("ore_variants", "ore_variants must be an object")
    allowed = set()
    for k in VARIANT_KEYS:
        v = var_raw.get(k, True)
        if v is None:
            v = True
        if not isinstance(v, bool):
            bad_request("ore_variants.%s" % k,
                        "ore_variants.%s must be a boolean" % k)
        if v:
            allowed.add(k)

    targets = {}
    unknown = []
    for name, qty in mats_raw.items():
        tid = sde.reproc_by_name.get(str(name).strip().lower())
        if tid is None:
            unknown.append(name)
            continue
        targets[tid] = targets.get(tid, 0) + int(qty)
    if unknown:
        raise BodyError(404, {"error": "UNKNOWN_ITEMS",
                              "details": sorted(unknown)})

    # ---- market data for selected hubs
    locs = {}
    for k in hubs:
        loc = state.location_for_name(HUB_BY_KEY[k])
        if loc is not None:
            locs[loc] = k
    all_hub_orders = [o for o in state.all_orders() if o.location_id in locs]
    by_loc_type = {}
    for o in all_hub_orders:
        by_loc_type.setdefault((o.location_id, o.type_id), []).append(o)
    sells_by_type = {}   # filtered sell orders, per type, across hubs
    pooled = {}          # tid -> (filtered buys, filtered sells) across hubs
    for (loc, tid), tos in by_loc_type.items():
        buys, sells = split_sides(tos)
        bt, st = thresholds(buys, sells)
        fb, fs = apply_filter(buys, sells, bt, st)
        fs = [o for o in fs if o.volume_remain > 0]
        if fs:
            sells_by_type.setdefault(tid, []).extend(fs)
        p = pooled.setdefault(tid, ([], []))
        p[0].extend(fb)
        p[1].extend(fs)

    def price5(tid):
        p = pooled.get(tid)
        if not p:
            return None, None
        return five_pct(p[0], True), five_pct(p[1], False)

    # ---- candidates
    variants = ore_variants(sde)
    model = YieldModel(sde, efficiency=eff)
    target_set = {m for m, q in targets.items()}
    cands = []
    for tid, orders in sells_by_type.items():
        if tid not in variants or variants[tid] not in allowed:
            continue
        mats = sde.materials.get(tid, [])
        if not any(m in target_set for m, _q in mats):
            continue
        cands.append(tid)
    cands.sort()
    if not cands:
        raise BodyError(404, {
            "error": "NO_CANDIDATES",
            "details": "No ore or gas with sell orders in the selected hubs "
                       "yields the requested materials"})

    need = {m: q for m, q in targets.items() if q > 0}
    missing = [sde.types.get(m, str(m)) for m in need
               if not any(m in dict(sde.materials[t]) for t in cands)]
    if missing:
        raise BodyError(400, {
            "error": "INFEASIBLE",
            "details": "No candidate yields: %s" % ", ".join(sorted(missing))})

    portions_sol = {}
    if need:
        portions_sol = _solve_compress(sde, model, cands, sells_by_type, need,
                                       cost_m3, ctax)

    # ---- build response
    buy_list = {}
    items_total = 0.0
    volume_total = 0.0
    produced = {}
    for tid in sorted(portions_sol, key=lambda t: sde.types.get(t, "")):
        n = portions_sol[tid]
        if n <= 0:
            continue
        portion = sde.type_info[tid]["portion"]
        qty = n * portion
        remaining = qty
        per_station = {}
        cost = 0.0
        for o in sorted(sells_by_type[tid],
                        key=lambda o: (o.price, o.location_id, o.order_id)):
            if remaining <= 0:
                break
            take = min(o.volume_remain, remaining)
            remaining -= take
            cost += take * o.price
            st = per_station.setdefault(state.station_name(o.location_id),
                                        [0, 0.0])
            st[0] += take
            st[1] += take * o.price
        vol = qty * sde.unit_volume(tid)
        items_total += cost
        volume_total += vol
        buy_list[sde.types.get(tid, str(tid))] = {
            "quantity": qty,
            "cost": round(cost, 2),
            "volume": round(vol, 4),
            "category": sde.reproc_class(tid),
            "purchases": {
                name: {"quantity": q, "total": round(t, 2),
                       "avg_price": round(t / q, 2) if q else 0.0}
                for name, (q, t) in sorted(per_station.items())
            },
        }
        mult = model.multiplier(tid)
        base = {}
        for m, q in sde.materials.get(tid, []):
            base[m] = base.get(m, 0) + q * n
        for m, tot in base.items():
            y = int(Decimal(tot) * mult)
            if y > 0:
                produced[m] = produced.get(m, 0) + y

    shipping = volume_total * cost_m3
    coll = items_total * ctax
    raw_ship = 0.0
    material_value = 0.0
    excess_value = 0.0
    yields = {}
    all_mats = set(produced) | set(targets)
    for m in sorted(all_mats, key=lambda t: sde.types.get(t, "")):
        actual = produced.get(m, 0)
        tgt = targets.get(m)
        b5, s5 = price5(m)
        if tgt is not None:
            raw_ship += tgt * sde.unit_volume(m) * cost_m3
            if s5 is not None:
                material_value += tgt * s5
        excess = actual - (tgt or 0)
        if excess > 0 and s5 is not None:
            excess_value += excess * s5
        yields[sde.types.get(m, str(m))] = {
            "target": tgt,
            "actual": actual,
            "buy": round(actual * b5, 2) if b5 is not None else 0.0,
            "sell": round(actual * s5, 2) if s5 is not None else 0.0,
        }
    return 200, {
        "buy_list": buy_list,
        "total": round(items_total + shipping + coll, 2),
        "shipping": round(shipping, 2),
        "collateral_tax": round(coll, 2),
        "items": round(items_total, 2),
        "raw_ship": round(raw_ship, 2),
        "material_value": round(material_value, 2),
        "excess_value": round(excess_value, 2),
        "yields": yields,
    }


def _infeasible(msg):
    raise BodyError(400, {"error": "INFEASIBLE", "details": msg})


def _solve_compress(sde, model, cands, sells_by_type, need, cost_m3, ctax):
    """Solve the MILP; return dict tid -> number of portions."""
    import numpy as np
    from scipy.optimize import milp, LinearConstraint, Bounds
    from scipy.sparse import lil_matrix

    mats = sorted(need)
    mrow = {m: i for i, m in enumerate(mats)}
    nc = len(cands)
    order_vars = []  # (cand index, order)
    for i, t in enumerate(cands):
        for o in sells_by_type[t]:
            order_vars.append((i, o))
    nv = nc + len(order_vars)
    c = np.zeros(nv)
    lb = np.zeros(nv)
    ub = np.full(nv, np.inf)
    integrality = np.zeros(nv)
    mult = {}
    for i, t in enumerate(cands):
        portion = sde.type_info[t]["portion"]
        avail = sum(o.volume_remain for o in sells_by_type[t])
        ub[i] = avail // portion
        integrality[i] = 1
        c[i] = portion * sde.unit_volume(t) * cost_m3
        mult[t] = float(model.multiplier(t))
    for j, (i, o) in enumerate(order_vars):
        c[nc + j] = o.price * (1 + ctax)
        ub[nc + j] = o.volume_remain
    # equality rows: portion*n_t - sum x_o = 0
    A_eq = lil_matrix((nc, nv))
    for i, t in enumerate(cands):
        A_eq[i, i] = sde.type_info[t]["portion"]
    for j, (i, o) in enumerate(order_vars):
        A_eq[i, nc + j] = -1.0
    # yield rows
    A_y = lil_matrix((len(mats), nv))
    per_portion = {}
    for i, t in enumerate(cands):
        for m, q in sde.materials.get(t, []):
            if m in mrow:
                per_portion[(t, m)] = per_portion.get((t, m), 0) + q
    for (t, m), q in per_portion.items():
        A_y[mrow[m], cands.index(t)] = q * mult[t]

    # quick feasibility check against max available portions
    for m in mats:
        cap = sum(yield_amount(sde, model, t, int(ub[i]), m)
                  for i, t in enumerate(cands))
        if cap < need[m]:
            _infeasible("Insufficient market volume to produce %d %s "
                        "(max %d)" % (need[m], sde.types.get(m, m), cap))

    slack = {m: 0.0 for m in mats}
    A_eq = A_eq.tocsr()
    A_y = A_y.tocsr()
    for _attempt in range(8):
        rhs = np.array([need[m] + slack[m] for m in mats], dtype=float)
        cons = [LinearConstraint(A_eq, 0, 0),
                LinearConstraint(A_y, rhs, np.inf)]
        res = milp(c, constraints=cons, integrality=integrality,
                   bounds=Bounds(lb, ub),
                   options={"mip_rel_gap": 1e-9, "time_limit": 60,
                            "presolve": True})
        if res.x is None:
            _infeasible("Cannot meet material targets with available "
                        "market volume")
        sol = {t: int(round(res.x[i])) for i, t in enumerate(cands)
               if round(res.x[i]) > 0}
        # verify exact (floored) yields
        deficit = {}
        for m in mats:
            got = sum(yield_amount(sde, model, t, n, m)
                      for t, n in sol.items())
            if got < need[m]:
                deficit[m] = need[m] - got
        if not deficit:
            return sol
        for m, d in deficit.items():
            slack[m] += d
    _infeasible("Cannot meet material targets with available market volume")


# --------------------------------------------------------------------------
# Profit finding
# --------------------------------------------------------------------------
VOLUME_COLUMNS = ["date", "region_id", "type_id", "average", "highest",
                  "lowest", "count", "volume"]


def handle_volumes(state, body):
    from datetime import date as _date
    rows = read_gz_csv(body, VOLUME_COLUMNS)
    parsed = []
    for lineno, r in rows:
        try:
            d = _date.fromisoformat(r["date"].strip()[:10])
            rid = parse_int(r["region_id"])
            tid = parse_int(r["type_id"])
            avg = float(r["average"])
            vol = float(r["volume"])
        except (ValueError, TypeError) as e:
            raise ApiError(400, "INVALID_FORMAT",
                           "Invalid value on row %d: %s" % (lineno, e))
        parsed.append((rid, tid, d, avg, vol))
    with state.lock:
        for rid, tid, d, avg, vol in parsed:
            state.history.setdefault((rid, tid), {})[d] = (avg, vol)
            state.history_dates.add(d)
    return 200, {"status": "VOLUME_UPDATED", "count": len(parsed)}


def history_days(state):
    if not state.history_dates:
        return 30
    lo, hi = min(state.history_dates), max(state.history_dates)
    return max((hi - lo).days + 1, 1)


def daily_stats(state, rid, tid, days):
    """Return (avg daily value, avg daily volume) with zero-filled days."""
    h = state.history.get((rid, tid))
    if not h:
        return 0.0, 0.0
    value = sum(a * v for a, v in h.values())
    vol = sum(v for _a, v in h.values())
    return value / days, vol / days


def _dec(v):
    from decimal import Decimal
    return Decimal(repr(float(v)))


def _step(x):
    from decimal import Decimal
    if x <= 0:
        return Decimal("0.01")
    exp = x.adjusted() - 3
    step = Decimal(1).scaleb(exp)
    return max(step, Decimal("0.01"))


def undercut(price):
    """Largest valid (4 significant digit) price strictly below price."""
    from decimal import Decimal, ROUND_FLOOR
    x = _dec(price) - Decimal("0.01")
    if x <= 0:
        return 0.01
    st = _step(x)
    return float((x / st).to_integral_value(rounding=ROUND_FLOOR) * st)


def overbid(price):
    """Smallest valid (4 significant digit) price strictly above price."""
    from decimal import Decimal, ROUND_CEILING
    x = _dec(price) + Decimal("0.01")
    st = _step(x)
    v = (x / st).to_integral_value(rounding=ROUND_CEILING) * st
    st2 = _step(v)
    if v % st2:
        v = (v / st2).to_integral_value(rounding=ROUND_CEILING) * st2
    return float(v)


def resolve_hub(state, raw, path="hub"):
    if raw is None:
        raw = "jita"
    if not isinstance(raw, str):
        bad_request(path, "Invalid hub %r" % (raw,))
    key = raw.strip().lower()
    station = HUB_BY_KEY.get(key)
    if station is None:
        for k, st in HUBS:
            if st.lower() == key:
                station = st
                break
    if station is None:
        bad_request(path, "Invalid hub %r; expected one of %s"
                    % (raw, [k for k, _ in HUBS]))
    loc = state.location_for_name(station)
    return station, loc


def station_system(state, loc):
    st = state.sde.stations.get(loc)
    if st:
        return st[1]
    cs = state.custom_stations.get(loc)
    if cs:
        return cs[2]
    return None


def hub_region(state, loc, orders=None):
    sys_id = station_system(state, loc)
    if sys_id is not None and sys_id in state.sde.systems:
        return state.sde.systems[sys_id][1]
    for o in orders or ():
        if o.location_id == loc:
            return state.region_of(o)
    return None


def effective_ts(state):
    if state.effective_ts is not None:
        return state.effective_ts
    return max((o.issued for o in state.all_orders()), default=None)


def count_recent(orders, eff, window_min):
    if eff is None:
        return 0
    n = 0
    for o in orders:
        age = (eff - o.issued).total_seconds() / 60.0
        if age <= window_min:
            n += 1
    return n


def lookup_config(state, api_key):
    if api_key is None or not api_key.strip():
        return None
    with state.lock:
        cfg = state.api_keys.get(api_key.strip())
    if cfg is None:
        raise BodyError(401, {"code": "BAD_API_KEY"})
    return cfg


def _rate(v, path, default):
    if v is None:
        return default
    if isinstance(v, str):
        try:
            v = float(v)
        except ValueError:
            bad_request(path, "%s must be a number" % path)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        bad_request(path, "%s must be a non-negative number" % path)
    v = float(v)
    if v > 1:
        v /= 100.0
    return v


def _pos_int(v, path, default):
    if v is None:
        return default
    if isinstance(v, str):
        try:
            v = parse_int(v)
        except ValueError:
            bad_request(path, "%s must be an integer" % path)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or \
            v != int(v) or v < 0:
        bad_request(path, "%s must be a non-negative integer" % path)
    return int(v)


def _number(v, path, default):
    if v is None:
        return default
    if isinstance(v, str):
        try:
            v = float(v)
        except ValueError:
            bad_request(path, "%s must be a number" % path)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        bad_request(path, "%s must be a number" % path)
    return float(v)


def type_name(sde, tid):
    n = sde.types.get(tid)
    return n if n and n.strip() else None


# ---- reprocess -----------------------------------------------------------
def sell_into_book(book, qty):
    """book: list of (price, volume) sorted desc. Return value."""
    value = 0.0
    left = qty
    for price, vol in book:
        if left <= 0:
            break
        take = min(vol, left)
        value += take * price
        left -= take
    return value


def handle_profit_reprocess(state, body, api_key):
    from decimal import Decimal
    sde = state.sde
    cfg = lookup_config(state, api_key)
    data = parse_json_body(body)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        bad_request("", "Request body must be a JSON object")
    k = _pos_int(data.get("k"), "k", 5)
    _station, loc = resolve_hub(state, data.get("hub"))
    sort_by = data.get("sort_by") or "profit"
    if sort_by not in ("roi", "profit"):
        bad_request("sort_by", "sort_by must be 'roi' or 'profit'")
    tax = _rate(data.get("sales_tax"), "sales_tax", 0.04)
    eff = data.get("scrap_efficiency")
    if eff is None:
        eff = DEFAULT_EFF["scrap"]
    eff = _rate(eff, "scrap_efficiency", 0.55)
    if eff > 1:
        bad_request("scrap_efficiency", "scrap_efficiency must be <= 1")
    if cfg is not None:
        eff_dec = YieldModel(sde, config=cfg)._config_pct("scrap", None) / 100
        if cfg.get("sales_tax") is not None:
            tax = cfg["sales_tax"]
    else:
        eff_dec = Decimal(repr(float(eff)))
    eff_f = float(eff_dec)

    orders = [o for o in state.all_orders() if o.location_id == loc] \
        if loc is not None else []
    groups = group_by_type(orders)
    books = {}
    for tid, tos in groups.items():
        b = sorted(((o.price, o.volume_remain) for o in tos
                    if o.is_buy and o.volume_remain > 0),
                   key=lambda x: -x[0])
        if b:
            books[tid] = b

    results = []
    for tid, tos in groups.items():
        name = type_name(sde, tid)
        if name is None or sde.reproc_class(tid) != "scrap":
            continue
        mats = {}
        for m, q in sde.materials.get(tid, []):
            mats[m] = mats.get(m, 0) + q
        if not mats or not any(m in books for m in mats):
            continue
        sells = sorted((o for o in tos if not o.is_buy and o.volume_remain > 0),
                       key=lambda o: (o.price, o.order_id))
        if not sells:
            continue
        portion = sde.type_info.get(tid, {}).get("portion", 1) or 1
        res = _reprocess_item(sells, portion, mats, books, eff_f, eff_dec, tax)
        if res is None:
            continue
        qty, cost, value, max_price = res
        profit = value * (1 - tax) - cost * (1 + tax)
        if profit <= 0 or cost <= 0:
            continue
        results.append({
            "item": name, "quantity": qty, "cost": cost, "value": value,
            "profit": profit, "roi": profit / cost * 100,
            "max_price": max_price,
        })
    results.sort(key=lambda r: (-r[sort_by], r["item"]))
    top = results[:k]
    out_items = [{
        "item": r["item"], "quantity": r["quantity"], "cost": r2(r["cost"]),
        "value": r2(r["value"]), "profit": r2(r["profit"]),
        "roi": r2(r["roi"]), "max_price": r2(r["max_price"]),
    } for r in top]
    cost = sum(r["cost"] for r in top)
    rev = sum(r["value"] for r in top)
    profit = sum(r["profit"] for r in top)
    return 200, {"cost": r2(cost), "revenue": r2(rev), "profit": r2(profit),
                 "items": out_items}


def _reprocess_item(sells, portion, mats, books, eff_f, eff_dec, tax):
    """Greedy marginal walk. Returns (qty, cost, value, max_price) or None."""
    # material book cursors
    cur = {}
    for m in mats:
        b = books.get(m, [])
        cur[m] = [0, b[0][1] if b else 0.0, b]
    y = {m: q * eff_f for m, q in mats.items()}
    si = 0
    s_left = sells[0].volume_remain
    bought = 0
    max_price = None
    guard = 0
    while si < len(sells) and guard < 1000000:
        guard += 1
        # value per portion at current levels and how many portions fit
        v = 0.0
        n_val = None
        for m, ym in y.items():
            idx, rem, b = cur[m]
            if idx < len(b) and ym > 0:
                v += ym * b[idx][0]
                cap = int(rem // ym)
                n_val = cap if n_val is None else min(n_val, cap)
        if v <= 0:
            break
        n_val = max(n_val or 0, 1)
        if s_left >= portion:
            price = sells[si].price
            cost_pp = price * portion
            n = min(s_left // portion, n_val)
            top_price = price
        else:
            # a single portion spanning multiple sell orders
            need = portion
            cost_pp = 0.0
            j, left = si, s_left
            top_price = None
            while need > 0 and j < len(sells):
                take = min(left, need)
                cost_pp += take * sells[j].price
                if take > 0:
                    top_price = sells[j].price
                need -= take
                left -= take
                if left <= 0:
                    j += 1
                    left = sells[j].volume_remain if j < len(sells) else 0
            if need > 0:
                break
            n = 1
        if v * (1 - tax) - cost_pp * (1 + tax) <= 0:
            break
        # consume sell orders
        units = n * portion
        bought += units
        max_price = top_price if max_price is None else max(max_price,
                                                            top_price)
        while units > 0 and si < len(sells):
            take = min(s_left, units)
            units -= take
            s_left -= take
            if s_left <= 0:
                si += 1
                s_left = sells[si].volume_remain if si < len(sells) else 0
        # consume buy book
        for m, ym in y.items():
            amt = ym * n
            c = cur[m]
            while amt > 1e-9 and c[0] < len(c[2]):
                take = min(c[1], amt)
                c[1] -= take
                amt -= take
                if c[1] <= 1e-9:
                    c[0] += 1
                    c[1] = c[2][c[0]][1] if c[0] < len(c[2]) else 0.0
    if bought <= 0:
        return None
    portions = bought // portion
    cost = 0.0
    left = bought
    for o in sells:
        if left <= 0:
            break
        take = min(o.volume_remain, left)
        cost += take * o.price
        left -= take
    value = 0.0
    for m, q in mats.items():
        n = int(q * portions * eff_dec)
        if n > 0:
            value += sell_into_book(books.get(m, []), n)
    return bought, cost, value, max_price


# ---- haul ----------------------------------------------------------------
def systems_within(sde, start, max_jumps):
    if not hasattr(sde, "_jumps"):
        adj = {}
        for r in sde._rows("mapSolarSystemJumps"):
            try:
                a = int(r["fromSolarSystemID"])
                b = int(r["toSolarSystemID"])
            except (ValueError, KeyError, TypeError):
                continue
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
        sde._jumps = adj
    dist = {start: 0}
    frontier = [start]
    d = 0
    while frontier and d < max_jumps:
        d += 1
        nxt = []
        for s in frontier:
            for t in sde._jumps.get(s, ()):
                if t not in dist:
                    dist[t] = d
                    nxt.append(t)
        frontier = nxt
    return dist


def handle_profit_haul(state, qs, api_key):
    sde = state.sde
    cfg = lookup_config(state, api_key)
    station, loc = resolve_hub(state, qs.get("hub") or "jita")
    capacity = _number(qs.get("capacity"), "capacity", float("inf"))
    if capacity < 0:
        bad_request("capacity", "capacity must be >= 0")
    shipping = _number(qs.get("shipping"), "shipping", 350.0)
    max_jumps = _pos_int(qs.get("max_jumps"), "max_jumps", 5)
    margin = _number(qs.get("margin"), "margin", 20.0)
    inc = qs.get("include_hubs")
    try:
        include_hubs = parse_bool(inc) if inc not in (None, "") else False
    except ValueError:
        bad_request("include_hubs", "include_hubs must be true/false")
    daily_value = _number(qs.get("daily_value"), "daily_value", 1e9)
    optimize = (qs.get("optimize") or "m3").strip().lower()
    if optimize not in ("m3", "roi", "profit"):
        bad_request("optimize", "optimize must be one of m3, roi, profit")
    tax = _rate(qs.get("sales_tax"), "sales_tax", 0.04)
    if cfg is not None and cfg.get("sales_tax") is not None:
        tax = cfg["sales_tax"]

    empty = {"cost": 0.0, "revenue": 0.0, "profit": 0.0,
             "purchases": {}, "sales": {}}
    if loc is None:
        return 200, empty
    all_orders = state.all_orders()
    hub_sys = station_system(state, loc)
    rid = hub_region(state, loc, all_orders)
    if hub_sys is None:
        return 200, empty
    reach = systems_within(sde, hub_sys, max_jumps)
    other_hubs = set()
    for _k, st in HUBS:
        l2 = state.location_for_name(st)
        if l2 is not None and l2 != loc:
            other_hubs.add(l2)

    hub_orders = {}
    src = {}
    for o in all_orders:
        if o.volume_remain <= 0:
            continue
        if o.location_id == loc:
            hub_orders.setdefault(o.type_id, []).append(o)
            continue
        if o.is_buy:
            continue
        if not include_hubs and o.location_id in other_hubs:
            continue
        s = station_system(state, o.location_id)
        if s is None:
            s = o.system_id
        if s not in reach:
            continue
        src.setdefault(o.type_id, []).append(o)

    days = history_days(state)
    eff = effective_ts(state)
    lots = []
    sell_prices = {}
    for tid, sells in src.items():
        name = type_name(sde, tid)
        if name is None:
            continue
        hos = hub_orders.get(tid, [])
        hb = [o for o in hos if o.is_buy]
        hs = [o for o in hos if not o.is_buy]
        if not hb and not hs:
            continue
        cands = []
        if hs:
            cands.append(undercut(min(o.price for o in hs)))
        if hb:
            cands.append(max(o.price for o in hb))
        sp = max(cands)
        dv, _dvol = daily_stats(state, rid, tid, days)
        if dv < daily_value:
            continue
        uvol = sde.unit_volume(tid)
        if uvol <= 0:
            continue
        sell_prices[tid] = sp
        for o in sells:
            buy_cost = o.price * (1 + tax)
            net = sp * (1 - tax)
            m = (net - buy_cost) / buy_cost * 100 if buy_cost > 0 else 0
            if m < margin:
                continue
            up = net - buy_cost - shipping * uvol
            if up <= 0:
                continue
            if optimize == "m3":
                key = up / uvol
            elif optimize == "roi":
                key = up / (buy_cost + shipping * uvol)
            else:
                key = up
            lots.append((-key, name, o.price, o.order_id, tid, o, uvol))
    lots.sort(key=lambda x: x[:4])
    cap = capacity
    bought = {}   # tid -> qty
    per_station = {}  # station name -> {item: [qty, total]}
    cost = 0.0
    total_vol = 0.0
    for _k, name, price, _oid, tid, o, uvol in lots:
        if cap < uvol:
            continue
        n = o.volume_remain
        if uvol > 0 and cap != float("inf"):
            n = min(n, int(cap / uvol + 1e-9))
        if n <= 0:
            continue
        cap -= n * uvol
        bought[tid] = bought.get(tid, 0) + n
        st = per_station.setdefault(state.station_name(o.location_id), {})
        e = st.setdefault(name, [0, 0.0])
        e[0] += n
        e[1] += n * price
        cost += n * price
        total_vol += n * uvol
    purchases = {}
    for st in sorted(per_station):
        purchases[st] = [{"item": it, "quantity": q, "total": r2(t)}
                         for it, (q, t) in sorted(per_station[st].items())]
    sales = {}
    revenue = 0.0
    for tid in sorted(bought, key=lambda t: sde.types.get(t, "")):
        q = bought[tid]
        sp = sell_prices[tid]
        rev = sp * q
        revenue += rev
        hs = [o for o in hub_orders.get(tid, []) if not o.is_buy]
        sales[sde.types[tid]] = {
            "sell_price": r2(sp),
            "total": q,
            "volume": r2(q * sde.unit_volume(tid)),
            "revenue": r2(rev),
            "competition": {
                "5_minutes": count_recent(hs, eff, 5),
                "1_hour": count_recent(hs, eff, 60),
                "1_day": count_recent(hs, eff, 1440),
            },
        }
    profit = revenue * (1 - tax) - cost * (1 + tax) - shipping * total_vol
    return 200, {"cost": r2(cost), "revenue": r2(revenue),
                 "profit": r2(profit), "purchases": purchases,
                 "sales": sales}


# ---- trade ---------------------------------------------------------------
def handle_profit_trade(state, body, api_key):
    sde = state.sde
    cfg = lookup_config(state, api_key)
    data = parse_json_body(body)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        bad_request("", "Request body must be a JSON object")
    _station, loc = resolve_hub(state, data.get("hub"))
    margin = _number(data.get("margin"), "margin", 20.0)
    sort_by = data.get("sorting_by", data.get("sort_by")) or "ppu"
    if sort_by not in ("ppu", "margin", "daily"):
        bad_request("sorting_by", "sorting_by must be ppu, margin or daily")
    k = _pos_int(data.get("k"), "k", 5)
    daily_traded = _number(data.get("daily_traded"), "daily_traded", 100e6)
    daily_volume = _number(data.get("daily_volume"), "daily_volume", 5.0)
    window = _number(data.get("competition_window"), "competition_window",
                     1440.0)
    max_bc = _pos_int(data.get("buy_competition"), "buy_competition", 3)
    max_sc = _pos_int(data.get("sell_competition"), "sell_competition", 3)
    tax = _rate(data.get("sales_tax"), "sales_tax", 0.04)
    if cfg is not None and cfg.get("sales_tax") is not None and \
            data.get("sales_tax") is None:
        tax = cfg["sales_tax"]
    if loc is None:
        return 200, {}
    all_orders = state.all_orders()
    rid = hub_region(state, loc, all_orders)
    groups = group_by_type([o for o in all_orders if o.location_id == loc
                            and o.volume_remain > 0])
    days = history_days(state)
    eff = effective_ts(state)
    rows = []
    for tid, tos in groups.items():
        name = type_name(sde, tid)
        if name is None:
            continue
        buys, sells = split_sides(tos)
        if not buys or not sells:
            continue
        bp = overbid(max(o.price for o in buys))
        sp = undercut(min(o.price for o in sells))
        if bp <= 0:
            continue
        ppu = sp - bp
        m = ppu / bp * 100
        if m < margin:
            continue
        value, volume = daily_stats(state, rid, tid, days)
        if value < daily_traded or volume < daily_volume:
            continue
        bc = count_recent(buys, eff, window)
        sc = count_recent(sells, eff, window)
        if bc > max_bc or sc > max_sc:
            continue
        dp = volume * 0.10 * ppu * (1 - tax)
        rows.append((name, {
            "margin": m, "value": value, "volume": volume, "ppu": ppu,
            "buy_competition": bc, "sell_competition": sc,
            "buy_price": bp, "sell_price": sp, "daily_profit": dp}))
    key = {"ppu": "ppu", "margin": "margin", "daily": "daily_profit"}[sort_by]
    rows.sort(key=lambda r: (-r[1][key], r[0]))
    out = {}
    for name, d in rows[:k]:
        out[name] = {kk: (r2(v) if isinstance(v, float) else v)
                     for kk, v in d.items()}
    return 200, out


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------
def make_handler(state):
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

        def _opt(self, qs, k):
            v = qs.get(k)
            if v is not None:
                return v
            for h in (k, k.replace("_", "-"), "X-" + k,
                      "X-" + k.replace("_", "-")):
                hv = self.headers.get(h)
                if hv is not None:
                    return hv
            return None

        def _dispatch(self, method):
            try:
                u = urlparse(self.path)
                qs = {k: v[-1] for k, v in
                      parse_qs(u.query, keep_blank_values=True).items()}
                parts = [p for p in u.path.split("/") if p]
                body = self._body() if method == "POST" else b""
                if method == "POST" and parts == ["v1", "prices"]:
                    opts = {k: self._opt(qs, k)
                            for k in ("market", "mode", "location_id")}
                    return self._send(*handle_prices(state, body, opts))
                if method == "POST" and parts == ["v1", "config"]:
                    return self._send(*handle_config(state, body))
                if method == "POST" and parts == ["v1", "reprocess"]:
                    return self._send(*handle_reprocess(
                        state, body, self.headers.get("X-API-Key")))
                if method == "POST" and parts == ["v1", "compress"]:
                    return self._send(*handle_compress(state, body))
                key = self.headers.get("X-API-Key")
                if method == "POST" and parts == ["v1", "volumes"]:
                    return self._send(*handle_volumes(state, body))
                if method == "POST" and parts == ["v1", "profit", "reprocess"]:
                    return self._send(*handle_profit_reprocess(
                        state, body, key))
                if method == "GET" and parts == ["v1", "profit", "haul"]:
                    return self._send(*handle_profit_haul(state, qs, key))
                if method == "POST" and parts == ["v1", "profit", "trade"]:
                    return self._send(*handle_profit_trade(state, body, key))
                if method == "POST" and parts == ["v1", "stations"]:
                    return self._send(*handle_stations(state, body))
                if method == "GET" and len(parts) == 3 and \
                        parts[:2] == ["v1", "market"]:
                    return self._send(*handle_region(state, parts[2], qs))
                if method == "GET" and len(parts) == 4 and \
                        parts[:2] == ["v1", "market"]:
                    return self._send(
                        *handle_region_type(state, parts[2], parts[3]))
                if method == "GET" and len(parts) == 3 and \
                        parts[:2] == ["v1", "hub-compare"]:
                    return self._send(*handle_hub_compare(state, parts[2]))
                self._send(404, {"error": "NOT_FOUND",
                                 "details": "No route for %s %s"
                                 % (method, u.path)})
            except ApiError as e:
                if e.body is not None:
                    self._send(e.status, e.body)
                else:
                    self._send(e.status,
                               {"error": e.error, "details": e.details})
            except Exception as e:  # noqa: BLE001
                self._send(500, {"error": "INTERNAL_ERROR", "details": str(e)})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


def main(argv=None):
    ap = argparse.ArgumentParser(description="Market tools API")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--address", default="0.0.0.0")
    ap.add_argument("--sde", required=True)
    args = ap.parse_args(argv)
    sde = SDE(args.sde)
    state = State(sde)
    try:  # warm up optimizer imports so the first /v1/compress is fast
        import scipy.optimize  # noqa: F401
        import scipy.sparse  # noqa: F401
        ore_variants(sde)
    except Exception:  # noqa: BLE001
        pass
    server = ThreadingHTTPServer((args.address, args.port), make_handler(state))
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
