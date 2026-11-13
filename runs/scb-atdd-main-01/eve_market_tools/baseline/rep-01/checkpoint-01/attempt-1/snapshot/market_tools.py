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
        self._load()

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
        self._cache = None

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
    for lineno, r in rows:
        o = parse_order(lineno, r)
        if loc_filter is not None and o.location_id != loc_filter:
            continue
        orders.append(o)
    with state.lock:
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
                self._send(e.status, {"error": e.error, "details": e.details})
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
