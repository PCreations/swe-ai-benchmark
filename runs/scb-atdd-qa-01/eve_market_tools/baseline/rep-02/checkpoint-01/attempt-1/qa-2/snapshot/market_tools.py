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
        self._load(sde_dir)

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

    def invalidate(self):
        self._cache = None

    # ---- ingestion ----
    def ingest_prices(self, body, market, mode, location_filter):
        rows = _decode_csv(body)
        idx = _check_header(rows[0], PRICE_COLUMNS)
        parsed = []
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
            if location_filter is not None and o.location_id != location_filter:
                continue
            o.region_id = None
            parsed.append(o)
        with self.lock:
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

class App:
    def __init__(self, sde):
        self.sde = sde
        self.store = Store(sde)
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
                elif method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "market"]:
                    status, payload = app.get_region(parts[2], params)
                elif method == "GET" and len(parts) == 4 and parts[:2] == ["v1", "market"]:
                    status, payload = app.get_region_type(parts[2], parts[3])
                elif method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "hub-compare"]:
                    status, payload = app.get_hub_compare(parts[2])
                else:
                    status, payload = 404, {"error": "NOT_FOUND", "details": "No route for %s %s" % (method, path)}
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
