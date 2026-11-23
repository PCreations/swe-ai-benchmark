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
O_ID, O_BUY, O_ISSUED, O_LOC, O_PRICE, O_SYS, O_TYPE, O_VOL = range(8)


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
                )
                parse_int(r["duration"])
                parse_int(r["min_volume"])
                parse_int(r["volume_total"])
            except (ValueError, TypeError) as e:
                raise ApiError(400, "INVALID_FORMAT",
                               "Invalid value on row %d: %s" % (lineno, e))
            if location_id is not None and o[O_LOC] != location_id:
                continue
            orders.append(o)
        with self.lock:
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
# HTTP
# --------------------------------------------------------------------------
STATE = None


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
                if parts == ["v1", "stations"]:
                    n = STATE.ingest_stations(body)
                    return self._send(200, {"status": "STATIONS_UPDATED", "count": n})
            elif method == "GET":
                if len(parts) == 3 and parts[:2] == ["v1", "market"]:
                    return self._send(200, STATE.market_region(parts[2], params))
                if len(parts) == 4 and parts[:2] == ["v1", "market"]:
                    return self._send(200, STATE.market_type(parts[2], parts[3]))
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


if __name__ == "__main__":
    main()
