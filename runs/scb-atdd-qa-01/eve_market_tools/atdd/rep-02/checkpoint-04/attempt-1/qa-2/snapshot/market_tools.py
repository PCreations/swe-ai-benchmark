"""Market tooling HTTP API: price ingestion, books, quotes, region & hub stats."""
import argparse
import bz2
import csv
import gzip
import io
import json
import os
import sys
import threading
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import compress as cp
import profit as pf
import reprocess as rp

csv.field_size_limit(sys.maxsize)

ORDER_SCHEMA = {
    "order_id": int, "duration": int, "is_buy_order": "bool", "issued": "date",
    "location_id": int, "min_volume": int, "price": float, "range": str,
    "system_id": int, "type_id": int, "volume_remain": int, "volume_total": int,
}
STATION_SCHEMA = ["location_id", "type", "name"]

MAIN_HUBS = [
    ("jita", "Jita IV - Moon 4 - Caldari Navy Assembly Plant"),
    ("amarr", "Amarr VIII (Oris) - Emperor Family Academy"),
    ("dodixie", "Dodixie IX - Moon 20 - Federation Navy Assembly Plant"),
    ("rens", "Rens VI - Moon 8 - Brutor Tribe Treasury"),
    ("hek", "Hek VIII - Moon 12 - Boundless Creation Factory"),
]
HUB_SUFFIXES = ["sell", "buy", "sell_volume", "buy_volume", "value",
                "sell_5pct", "buy_5pct"]


class ApiError(Exception):
    def __init__(self, status, error, details):
        super().__init__(details)
        self.status = status
        self.error = error
        self.details = details


# --------------------------------------------------------------------- SDE
def _read_sde_csv(sde_dir, name):
    path = os.path.join(sde_dir, name + ".csv.bz2")
    if os.path.exists(path):
        fh = io.TextIOWrapper(bz2.open(path, "rb"), encoding="utf-8", newline="")
    else:
        fh = open(os.path.join(sde_dir, name + ".csv"), encoding="utf-8", newline="")
    with fh:
        yield from csv.DictReader(fh)


class SDE:
    def __init__(self, sde_dir):
        self.type_names = {}
        for r in _read_sde_csv(sde_dir, "invTypes"):
            self.type_names[int(r["typeID"])] = r["typeName"]
        self.region_names = {}
        for r in _read_sde_csv(sde_dir, "mapRegions"):
            self.region_names[int(r["regionID"])] = r["regionName"]
        self.system_region = {}
        self.system_by_name = {}
        for r in _read_sde_csv(sde_dir, "mapSolarSystems"):
            sid = int(r["solarSystemID"])
            self.system_region[sid] = int(r["regionID"])
            self.system_by_name[r["solarSystemName"].lower()] = sid
        self.stations = {}  # id -> (name, system, region)
        self.station_by_name = {}
        for r in _read_sde_csv(sde_dir, "staStations"):
            sid = int(r["stationID"])
            self.stations[sid] = (r["stationName"], int(r["solarSystemID"]),
                                  int(r["regionID"]))
            self.station_by_name[r["stationName"]] = sid
        self.jumps = {}
        for r in _read_sde_csv(sde_dir, "mapSolarSystemJumps"):
            a, b = int(r["fromSolarSystemID"]), int(r["toSolarSystemID"])
            self.jumps.setdefault(a, set()).add(b)
            self.jumps.setdefault(b, set()).add(a)


# ------------------------------------------------------------------ parsing
def _parse_bool(v):
    s = v.strip().lower()
    if s in ("true", "1", "t", "yes", "y"):
        return True
    if s in ("false", "0", "f", "no", "n"):
        return False
    raise ValueError("invalid boolean %r" % v)


def _parse_int(v):
    try:
        return int(v)
    except ValueError:
        f = float(v)
        if not f.is_integer():
            raise
        return int(f)


def _parse_date(v):
    s = v.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def _decode_gz_csv(body, required):
    try:
        raw = gzip.decompress(body)
    except (OSError, EOFError, zlib.error) as e:
        raise ApiError(400, "INVALID_FORMAT", "could not decompress gzip body: %s" % e)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ApiError(400, "INVALID_FORMAT", "body is not valid UTF-8: %s" % e)
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""))
        header = [h.strip() for h in (reader.fieldnames or [])]
        reader.fieldnames = header
        missing = [c for c in required if c not in header]
        if missing:
            raise ApiError(400, "INVALID_FORMAT",
                           "missing required columns: %s" % ", ".join(missing))
        return list(reader)
    except csv.Error as e:
        raise ApiError(400, "INVALID_FORMAT", "CSV parse error: %s" % e)


def parse_orders(body):
    rows = _decode_gz_csv(body, list(ORDER_SCHEMA))
    out = []
    for i, r in enumerate(rows, start=2):
        o = {}
        for col, kind in ORDER_SCHEMA.items():
            v = r.get(col)
            if v is None:
                raise ApiError(400, "INVALID_FORMAT", "line %d: missing value for %s" % (i, col))
            try:
                if kind == "bool":
                    o[col] = _parse_bool(v)
                elif kind == "date":
                    o[col] = _parse_date(v)
                elif kind is int:
                    o[col] = _parse_int(v)
                elif kind is float:
                    o[col] = float(v)
                else:
                    o[col] = v
            except (ValueError, TypeError) as e:
                raise ApiError(400, "INVALID_FORMAT",
                               "line %d: invalid value %r for column %s (%s)" % (i, v, col, e))
        out.append(o)
    return out


def parse_stations(body):
    rows = _decode_gz_csv(body, STATION_SCHEMA)
    out = []
    for i, r in enumerate(rows, start=2):
        try:
            lid = int(r["location_id"])
        except (ValueError, TypeError):
            raise ApiError(400, "INVALID_FORMAT",
                           "line %d: invalid location_id %r" % (i, r.get("location_id")))
        typ = (r.get("type") or "").strip()
        if typ not in ("Structure", "Station"):
            raise ApiError(400, "INVALID_FORMAT",
                           "line %d: type must be Structure or Station, got %r" % (i, typ))
        name = r.get("name")
        if name is None:
            raise ApiError(400, "INVALID_FORMAT", "line %d: missing name" % i)
        out.append((lid, typ, name))
    return out


# ------------------------------------------------------------------- maths
def five_pct(orders, is_buy):
    """Volume weighted average price of the best 5% of volume."""
    total = sum(o["volume_remain"] for o in orders)
    if total <= 0:
        return None
    target = total * 0.05
    ordered = sorted(orders, key=lambda o: o["price"], reverse=is_buy)
    acc = 0.0
    value = 0.0
    for o in ordered:
        take = min(o["volume_remain"], target - acc)
        if take <= 0:
            break
        acc += take
        value += take * o["price"]
        if acc >= target:
            break
    return value / acc if acc > 0 else None


def thresholds(ref_orders):
    buys = [o["price"] for o in ref_orders if o["is_buy_order"]]
    sells = [o["price"] for o in ref_orders if not o["is_buy_order"]]
    bt = max(buys) * 0.1 if buys else None
    st = min(sells) * 10 if sells else None
    return bt, st


def apply_filter(orders, bt, st):
    out = []
    for o in orders:
        if o["is_buy_order"]:
            if bt is None or o["price"] >= bt:
                out.append(o)
        else:
            if st is None or o["price"] <= st:
                out.append(o)
    return out


def _r2(v):
    return None if v is None else round(v, 2)


def _billions(v):
    return round(v / 1e9, 2)


# -------------------------------------------------------------------- state
class Market:
    def __init__(self, sde):
        self.sde = sde
        self.lock = threading.Lock()
        self.books = {}  # market name -> {order_id: order}
        self.custom_stations = {}  # location_id -> (type, name)
        self.repro = None
        self._variants = None
        self.keys = rp.KeyStore()
        self.history = pf.History()
        self.effective_ts = None

    # -- ingestion
    def ingest_prices(self, body, market, mode, location_id):
        if mode not in ("replace", "append"):
            raise ApiError(400, "INVALID_FORMAT", "mode must be 'replace' or 'append'")
        loc = None
        if location_id not in (None, ""):
            try:
                loc = int(location_id)
            except ValueError:
                raise ApiError(400, "INVALID_FORMAT", "location_id must be an integer")
        orders = parse_orders(body)
        latest = max((o["issued"] for o in orders), default=None)
        if loc is not None:
            orders = [o for o in orders if o["location_id"] == loc]
        with self.lock:
            if mode == "replace" or market not in self.books:
                book = {}
            else:
                book = dict(self.books[market])
            for o in orders:
                prev = book.get(o["order_id"])
                if prev is None or o["issued"] >= prev["issued"]:
                    book[o["order_id"]] = o
            self.books[market] = book
            if latest is not None:
                self.effective_ts = latest
        return len(orders)

    def ingest_volumes(self, body):
        rows = _decode_gz_csv(body, ["date", "region_id", "type_id", "average", "volume"])
        try:
            parsed = pf.parse_history_rows(rows)
        except pf.ProfitError as e:
            raise ApiError(400, "INVALID_FORMAT", e.details)
        with self.lock:
            self.history.add(parsed)
        return len(parsed)

    # -- profit finding
    def _hub(self, name):
        if name is None:
            name = "jita"
        if not isinstance(name, str) or name.lower() not in dict(MAIN_HUBS):
            raise ApiError(400, "INVALID_FORMAT",
                           "hub must be one of Jita, Amarr, Dodixie, Rens, Hek")
        key = name.lower()
        lid = self.sde.station_by_name.get(dict(MAIN_HUBS)[key])
        st = self.sde.stations.get(lid)
        return key, lid, st[1], st[2]

    def _eff(self, orders):
        if self.effective_ts is not None:
            return self.effective_ts
        return max((o["issued"] for o in orders), default=None)

    @staticmethod
    def _num(v, name, default, kind=float, minimum=None):
        if v is None or v == "":
            return default
        if isinstance(v, bool):
            raise ApiError(400, "INVALID_FORMAT", "%s must be a number" % name)
        try:
            n = float(v)
            if kind is int:
                if not n.is_integer():
                    raise ValueError
                n = int(n)
        except (TypeError, ValueError):
            raise ApiError(400, "INVALID_FORMAT", "%s must be a number" % name)
        if minimum is not None and n < minimum:
            raise ApiError(400, "INVALID_FORMAT", "%s must be >= %s" % (name, minimum))
        return n

    def _tax(self, v):
        try:
            return pf.tax_rate(self._num(v, "sales_tax", None))
        except pf.ProfitError as e:
            raise ApiError(400, "INVALID_FORMAT", e.details)

    def profit_reprocess(self, body, api_key):
        if not isinstance(body, dict):
            raise ApiError(400, "INVALID_FORMAT", "request body must be a JSON object")
        _, lid, _, _ = self._hub(body.get("hub"))
        k = self._num(body.get("k"), "k", 5, int, 0)
        sort_by = body.get("sort_by") or "profit"
        if sort_by not in ("roi", "profit"):
            raise ApiError(400, "INVALID_FORMAT", "sort_by must be 'roi' or 'profit'")
        tax = self._tax(body.get("sales_tax"))
        mult = self._num(body.get("scrap_efficiency"), "scrap_efficiency",
                         rp.DEFAULT_EFFICIENCY["scrap"], float, 0)
        if mult > 1:
            mult /= 100.0
        if api_key not in (None, ""):
            cfg = self.keys.get(api_key)
            if cfg is None:
                raise rp.ReprocessError(401, {"code": "BAD_API_KEY"})
            mult = rp.ConfigYields(cfg, self.repro).multiplier("scrap", None)
        orders = [o for o in self.all_orders() if o["location_id"] == lid]
        return pf.best_reprocess(orders, self.repro, self.sde.type_names, mult, tax,
                                 k, sort_by)

    def profit_haul(self, opt):
        key, lid, system, region = self._hub(opt("hub"))
        optimize = opt("optimize") or "profit"
        if optimize not in ("m3", "roi", "profit"):
            raise ApiError(400, "INVALID_FORMAT", "optimize must be m3, roi or profit")
        inc = opt("include_hubs")
        try:
            include = _parse_bool(inc) if inc not in (None, "") else False
        except ValueError:
            raise ApiError(400, "INVALID_FORMAT", "include_hubs must be true or false")
        params = {
            "capacity": self._num(opt("capacity"), "capacity", float("inf"), float, 0),
            "shipping": self._num(opt("shipping"), "shipping", 350.0, float, 0),
            "margin": self._num(opt("margin"), "margin", 20.0),
            "daily_value": self._num(opt("daily_value"), "daily_value", 1e9),
            "optimize": optimize, "include_hubs": include,
            "tax": self._tax(opt("sales_tax")),
        }
        max_jumps = self._num(opt("max_jumps"), "max_jumps", 5, int, 0)
        orders = self.all_orders()
        others = {self.sde.station_by_name.get(n) for k2, n in MAIN_HUBS if k2 != key}
        ctx = {
            "orders": orders, "hub_station": lid, "hub_region": region,
            "dist": pf.jump_distances(self.sde.jumps, system, max_jumps),
            "other_hub_stations": others, "station_name": self.station_name,
            "names": self.sde.type_names, "volume": self.repro.volume,
            "history": self.history, "eff": self._eff(orders),
        }
        return pf.best_haul(ctx, params)

    def profit_trade(self, body):
        if not isinstance(body, dict):
            raise ApiError(400, "INVALID_FORMAT", "request body must be a JSON object")
        _, lid, _, region = self._hub(body.get("hub"))
        sorting = body.get("sorting_by") or body.get("sort_by") or "ppu"
        if sorting not in ("ppu", "margin", "daily"):
            raise ApiError(400, "INVALID_FORMAT", "sorting_by must be ppu, margin or daily")
        p = {
            "margin": self._num(body.get("margin"), "margin", 20.0),
            "sorting_by": sorting,
            "k": self._num(body.get("k"), "k", 5, int, 0),
            "daily_traded": self._num(body.get("daily_traded"), "daily_traded", 1e8),
            "daily_volume": self._num(body.get("daily_volume"), "daily_volume", 5.0),
            "window": self._num(body.get("competition_window"), "competition_window",
                                1440.0, float, 0),
            "buy_competition": self._num(body.get("buy_competition"),
                                         "buy_competition", 3, int, 0),
            "sell_competition": self._num(body.get("sell_competition"),
                                          "sell_competition", 3, int, 0),
            "tax": self._tax(body.get("sales_tax")),
        }
        all_orders = self.all_orders()
        orders = [o for o in all_orders if o["location_id"] == lid]
        return pf.best_trade(orders, region, self.sde.type_names, self.history,
                             self._eff(all_orders), p)

    def ingest_stations(self, body):
        rows = parse_stations(body)
        with self.lock:
            for lid, typ, name in rows:
                self.custom_stations[lid] = (typ, name)
        return len(rows)

    # -- helpers
    def station_name(self, lid):
        st = self.sde.stations.get(lid)
        if st:
            return st[0]
        c = self.custom_stations.get(lid)
        if c:
            return c[1]
        return str(lid)

    def _structure_region(self, lid):
        c = self.custom_stations.get(lid)
        if not c:
            return None
        name = c[1]
        sysname = name.split(" - ")[0].strip().lower()
        sid = self.sde.system_by_name.get(sysname)
        if sid is None:
            sid = self.sde.system_by_name.get(name.split(" ")[0].strip().lower())
        return self.sde.system_region.get(sid) if sid is not None else None

    def order_region(self, o):
        r = self.sde.system_region.get(o["system_id"])
        if r is not None:
            return r
        st = self.sde.stations.get(o["location_id"])
        if st:
            return st[2]
        return self._structure_region(o["location_id"])

    def all_orders(self):
        merged = {}
        with self.lock:
            books = [self.books[k] for k in sorted(self.books)]
        for book in books:
            for oid, o in book.items():
                prev = merged.get(oid)
                if prev is None or o["issued"] > prev["issued"]:
                    merged[oid] = o
        return list(merged.values())

    def _check_type(self, type_id):
        if type_id not in self.sde.type_names:
            raise ApiError(404, "UNKNOWN_ITEMS", "unknown type id: %s" % type_id)

    def _region_context(self, region_id):
        if region_id not in self.sde.region_names:
            raise ApiError(404, "UNKNOWN_ITEMS", "unknown region id: %s" % region_id)
        orders = [o for o in self.all_orders() if self.order_region(o) == region_id]
        counts = {}
        for o in orders:
            if not o["is_buy_order"]:
                counts[o["location_id"]] = counts.get(o["location_id"], 0) + 1
        hub = None
        if counts:
            hub = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        by_type = {}
        for o in orders:
            by_type.setdefault(o["type_id"], []).append(o)
        return orders, hub, by_type

    @staticmethod
    def _type_filtered(type_orders, hub):
        # Outlier cutoffs are computed over all of the type's orders in the
        # region; prices are later read from the hub subset.
        bt, st = thresholds(type_orders)
        filt = apply_filter(type_orders, bt, st)
        return filt, [o for o in filt if o["location_id"] == hub], bt, st

    # -- endpoints
    def region_stats(self, region_id, type_ids=None, hubs=None):
        orders, hub, by_type = self._region_context(region_id)
        filtered = {}
        hub_filtered = {}
        for tid, tos in by_type.items():
            f, hf, _, _ = self._type_filtered(tos, hub)
            filtered[tid] = f
            hub_filtered[tid] = hf
        all_f = [o for f in filtered.values() for o in f]
        sells = [o for o in all_f if not o["is_buy_order"]]
        buys = [o for o in all_f if o["is_buy_order"]]
        result = {
            "name": self.sde.region_names[region_id],
            "sell_orders": len(sells),
            "buy_orders": len(buys),
            "sell_value": _billions(sum(o["price"] * o["volume_remain"] for o in sells)),
            "buy_value": _billions(sum(o["price"] * o["volume_remain"] for o in buys)),
            "unique_items": len({o["type_id"] for o in all_f}),
        }
        if type_ids is not None:
            types = {}
            for tid in type_ids:
                f = filtered.get(tid, [])
                hf = hub_filtered.get(tid, [])
                hb = [o["price"] for o in hf if o["is_buy_order"]]
                hs = [o["price"] for o in hf if not o["is_buy_order"]]
                buy = max(hb) if hb else None
                sell = min(hs) if hs else None
                split = (buy + sell) / 2 if buy is not None and sell is not None else None
                types[self.sde.type_names[tid]] = {
                    "buy": _r2(buy), "sell": _r2(sell), "split": _r2(split),
                    "buy_orders": sum(1 for o in f if o["is_buy_order"]),
                    "sell_orders": sum(1 for o in f if not o["is_buy_order"]),
                }
            result["types"] = types
        if hubs is not None:
            per = {}
            for o in sells:
                e = per.setdefault(o["location_id"], [0, 0.0])
                e[0] += 1
                e[1] += o["price"] * o["volume_remain"]
            ranked = sorted(per.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))
            result["hubs"] = [
                {"station": self.station_name(lid), "orders": n,
                 "sell_value": _billions(v)}
                for lid, (n, v) in ranked[:max(hubs, 0)]
            ]
        return result

    @staticmethod
    def _side_stats(filt):
        buys = [o for o in filt if o["is_buy_order"]]
        sells = [o for o in filt if not o["is_buy_order"]]
        buy = max((o["price"] for o in buys), default=None)
        sell = min((o["price"] for o in sells), default=None)
        return {
            "buys": buys, "sells": sells, "buy": buy, "sell": sell,
            "buy_5pct": five_pct(buys, True), "sell_5pct": five_pct(sells, False),
            "buy_volume": sum(o["volume_remain"] for o in buys),
            "sell_volume": sum(o["volume_remain"] for o in sells),
        }

    def type_stats(self, region_id, type_id):
        orders, hub, by_type = self._region_context(region_id)
        self._check_type(type_id)
        tos = by_type.get(type_id, [])
        filt, _, bt, st = self._type_filtered(tos, hub)
        s = self._side_stats(filt)
        total = (_billions(s["sell_5pct"] * s["sell_volume"])
                 if s["sell_5pct"] is not None else 0.0)
        return {
            "name": self.sde.type_names[type_id],
            "buy": _r2(s["buy"]), "sell": _r2(s["sell"]),
            "buy_5pct": _r2(s["buy_5pct"]), "sell_5pct": _r2(s["sell_5pct"]),
            "buy_orders": len(s["buys"]), "sell_orders": len(s["sells"]),
            "buy_threshold": _r2(bt), "sell_threshold": _r2(st),
            "buy_volume": s["buy_volume"], "sell_volume": s["sell_volume"],
            "total_value": total,
        }

    def _hub_orders(self, key, station_name):
        lid = self.sde.station_by_name.get(station_name)
        with self.lock:
            book = self.books.get(key)
            if book is not None:
                orders = list(book.values())
                at = [o for o in orders if o["location_id"] == lid]
                return at if at else orders
        at = [o for o in self.all_orders() if o["location_id"] == lid]
        return at if at else None

    def hub_compare(self, type_id):
        self._check_type(type_id)
        out = {}
        any_data = False
        for key, sname in MAIN_HUBS:
            orders = self._hub_orders(key, sname)
            if not orders:
                continue
            any_data = True
            tos = [o for o in orders if o["type_id"] == type_id]
            if not tos:
                for suf in HUB_SUFFIXES:
                    out["%s_%s" % (key, suf)] = None
                continue
            bt, st = thresholds(tos)
            s = self._side_stats(apply_filter(tos, bt, st))
            value = (_billions(s["sell_5pct"] * s["sell_volume"])
                     if s["sell_5pct"] is not None else None)
            out[key + "_sell"] = _r2(s["sell"])
            out[key + "_buy"] = _r2(s["buy"])
            out[key + "_sell_volume"] = s["sell_volume"]
            out[key + "_buy_volume"] = s["buy_volume"]
            out[key + "_value"] = value
            out[key + "_sell_5pct"] = _r2(s["sell_5pct"])
            out[key + "_buy_5pct"] = _r2(s["buy_5pct"])
        if not any_data:
            raise ApiError(404, "NO_PRICE_DATA", "no price data available for any main hub")
        return out


    # -- reprocessing
    def _hub_system_orders(self, key, station_name):
        """Whole market book for the hub when uploaded; else orders in the hub system."""
        lid = self.sde.station_by_name.get(station_name)
        st = self.sde.stations.get(lid)
        system = st[1] if st else None

        def in_system(o):
            return o["system_id"] == system or o["location_id"] == lid

        with self.lock:
            book = self.books.get(key)
            if book is not None:
                # The hub's own market book is the hub-specific price source:
                # every order uploaded for that market counts.
                return list(book.values())
        at = [o for o in self.all_orders() if in_system(o)]
        return at if at else None

    def hub_prices(self, market_name, type_ids):
        """Per-type hub prices, or None when the hub has no data loaded."""
        key = market_name.lower()
        sname = dict(MAIN_HUBS)[key]
        # Hub prices are the hub station's own prices (as /v1/hub-compare
        # reports them); orders elsewhere in an uploaded region book do not count.
        orders = self._hub_orders(key, sname)
        if not orders:
            return None
        by_type = {}
        for o in orders:
            if o["type_id"] in type_ids:
                by_type.setdefault(o["type_id"], []).append(o)
        out = {}
        for tid in type_ids:
            tos = by_type.get(tid)
            if not tos:
                out[tid] = None
                continue
            bt, st = thresholds(tos)
            out[tid] = self._side_stats(apply_filter(tos, bt, st))
        return out

    def reprocess(self, body, api_key):
        data = self.repro
        if not isinstance(body, dict):
            raise ApiError(400, "INVALID_FORMAT", "request body must be a JSON object")
        yields = None
        if api_key not in (None, ""):
            cfg = self.keys.get(api_key)
            if cfg is None:
                raise rp.ReprocessError(401, {"code": "BAD_API_KEY"})
            yields = rp.ConfigYields(cfg, data)
        items = body.get("items")
        if not isinstance(items, dict) or not items:
            raise ApiError(400, "INVALID_FORMAT", "items must be a non-empty object")
        for name, q in items.items():
            if isinstance(q, bool) or not isinstance(q, int) or q <= 0:
                raise ApiError(400, "INVALID_FORMAT",
                               "quantity for %r must be a positive integer" % name)
        unknown = sorted(n for n in items if data.lookup(n) is None)
        if unknown:
            raise ApiError(404, "UNKNOWN_ITEMS", unknown)
        eff = dict(rp.DEFAULT_EFFICIENCY)
        e = body.get("efficiency")
        if e is not None:
            if not isinstance(e, dict):
                raise ApiError(400, "INVALID_FORMAT", "efficiency must be an object")
            for k in eff:
                v = e.get(k)
                if v is None:
                    continue
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                    raise ApiError(400, "INVALID_FORMAT",
                                   "efficiency.%s must be a number between 0 and 1" % k)
                eff[k] = float(v)
        drill = body.get("drill_down", False)
        if drill is None:
            drill = False
        if not isinstance(drill, bool):
            raise ApiError(400, "INVALID_FORMAT", "drill_down must be a boolean")
        mname = body.get("market")
        if mname is not None:
            if not isinstance(mname, str) or mname.lower() not in dict(MAIN_HUBS):
                raise ApiError(400, "INVALID_FORMAT",
                               "market must be one of Jita, Amarr, Dodixie, Rens, Hek or null")
        if yields is None:
            yields = rp.EfficiencyYields(eff)

        inputs = {}
        for name, q in items.items():
            tid = data.lookup(name)
            inputs[tid] = inputs.get(tid, 0) + q
        products, lowest = rp.reprocess(data, inputs, yields, drill)

        prices = None
        if mname is not None:
            prices = self.hub_prices(mname, set(inputs) | set(products))

        def summary(stock):
            vol = sum(q * data.volume.get(t, 0.0) for t, q in stock.items())
            res = {"volume": _r2(vol)}
            for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
                if prices is None:
                    res[k] = None
                else:
                    # Totals use the hub's 2-decimal unit price (as
                    # /v1/hub-compare reports it) times the quantity.
                    res[k] = _r2(sum(q * _r2(prices[t][k]) for t, q in stock.items()
                                     if prices.get(t) and prices[t][k] is not None))
            return res

        prods = {}
        for tid in sorted(products, key=lambda t: data.names[t]):
            q = products[tid]
            entry = {"quantity": q, "volume": _r2(q * data.volume.get(tid, 0.0))}
            for k in ("buy", "sell"):
                if prices is None:
                    entry[k] = None
                else:
                    # Hub has data but no orders for this item: it is worth 0 there.
                    p = prices.get(tid)
                    entry[k] = _r2(q * _r2(p[k])) if p and p[k] is not None else 0.0
            prods[data.names[tid]] = entry
        return {
            "inputs": summary(inputs),
            "outputs": summary(products),
            "yields": {k: round(v, 6) for k, v in lowest.items()},
            "products": prods,
        }

    # -- compression
    def compress(self, body):
        data = self.repro
        if not isinstance(body, dict):
            raise ApiError(400, "INVALID_FORMAT", "request body must be a JSON object")
        materials = body.get("materials")
        if not isinstance(materials, dict) or not materials:
            raise ApiError(400, "INVALID_FORMAT", "materials must be a non-empty object")
        for name, q in materials.items():
            if isinstance(q, bool) or not isinstance(q, int) or q < 0:
                raise ApiError(400, "INVALID_FORMAT",
                               "quantity for %r must be a non-negative integer" % name)
        unknown = sorted(n for n in materials if data.lookup(n) is None)
        if unknown:
            raise ApiError(404, "UNKNOWN_ITEMS", unknown)

        def num(name, default):
            v = body.get(name)
            if v is None:
                return default
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                raise ApiError(400, "INVALID_FORMAT", "%s must be a non-negative number" % name)
            return float(v)

        rate = num("cost_per_m3", 0.0)
        tax = num("collateral_tax", 0.0)
        eff = dict(rp.DEFAULT_EFFICIENCY)
        e = body.get("efficiencies")
        if e is not None:
            if not isinstance(e, dict):
                raise ApiError(400, "INVALID_FORMAT", "efficiencies must be an object")
            for k in eff:
                v = e.get(k)
                if v is None:
                    continue
                if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                    raise ApiError(400, "INVALID_FORMAT",
                                   "efficiencies.%s must be a non-negative number" % k)
                eff[k] = float(v)
        variants = {k: True for k, _ in cp.VARIANT_MULTS}
        ov = body.get("ore_variants")
        if ov is not None:
            if not isinstance(ov, dict):
                raise ApiError(400, "INVALID_FORMAT", "ore_variants must be an object")
            for k in variants:
                if ov.get(k) is not None:
                    variants[k] = bool(ov.get(k))
        hubs = body.get("hubs")
        if hubs is None:
            hubs = [k for k, _ in MAIN_HUBS]
        if isinstance(hubs, str):
            hubs = [hubs]
        if not isinstance(hubs, list) or not all(isinstance(h, str) for h in hubs):
            raise ApiError(400, "INVALID_FORMAT", "hubs must be a list of hub names")
        hub_names = dict(MAIN_HUBS)
        keys = []
        for h in hubs:
            k = h.strip().lower()
            if k not in hub_names:
                raise ApiError(400, "INVALID_FORMAT", "unknown hub %r" % h)
            if k not in keys:
                keys.append(k)

        targets = {}
        for name, q in materials.items():
            tid = data.lookup(name)
            targets[tid] = targets.get(tid, 0) + q

        orders = {}
        for k in keys:
            for o in self._hub_system_orders(k, hub_names[k]) or []:
                orders.setdefault(o["order_id"], o)
        by_type = {}
        for o in orders.values():
            by_type.setdefault(o["type_id"], []).append(o)

        if self._variants is None:
            self._variants = cp.variant_of(data)
        active = {t for t, q in targets.items() if q > 0}
        cands = []
        for tid, tos in by_type.items():
            kind = data.kind.get(tid)
            mats = data.materials.get(tid)
            if kind not in ("ore", "gas") or not mats:
                continue
            if kind == "ore" and not variants.get(self._variants.get(tid, "base"), True):
                continue
            if not any(m in targets for m, _ in mats):
                continue
            sells = sorted((o for o in tos if not o["is_buy_order"] and o["volume_remain"] > 0),
                           key=lambda o: (o["price"], o["order_id"]))
            if not sells:
                continue
            cands.append(cp.Candidate(
                tid, data.portion.get(tid, 1), data.volume.get(tid, 0.0), kind,
                eff[kind], mats, [(o["price"], o["volume_remain"], o) for o in sells]))
        cands.sort(key=lambda c: c.tid)
        if not cands:
            raise ApiError(404, "NO_CANDIDATES",
                           "no ore or gas on sale in the selected hubs yields the requested materials")
        if active:
            try:
                plan = cp.optimise(cands, {t: targets[t] for t in active}, rate, tax)
            except cp.Infeasible:
                raise ApiError(400, "INFEASIBLE",
                               "available market volume cannot satisfy the requested materials")
        else:
            plan = {}

        buy_list = {}
        items = 0.0
        volume = 0.0
        produced = {}
        for c in cands:
            p = plan.get(c.tid)
            if not p:
                continue
            for m, q in c.yields(p).items():
                produced[m] = produced.get(m, 0) + q
            left = p * c.portion
            purchases = {}
            cost = 0.0
            for price, units, o in c.orders:
                if left <= 0:
                    break
                take = min(units, left)
                left -= take
                cost += take * price
                st = purchases.setdefault(self.station_name(o["location_id"]), [0, 0.0])
                st[0] += take
                st[1] += take * price
            vol = p * c.portion * c.unit_volume
            items += cost
            volume += vol
            buy_list[data.names[c.tid]] = {
                "quantity": p * c.portion,
                "cost": _r2(cost),
                "volume": _r2(vol),
                "category": c.kind,
                "purchases": {name: {"quantity": q, "total": _r2(tot),
                                     "avg_price": _r2(tot / q)}
                              for name, (q, tot) in sorted(purchases.items())},
            }

        price_tids = set(targets) | set(produced)
        # Material prices: each selected hub's own price (orders at the hub
        # station, as /v1/hub-compare reports them). Hubs are not pooled into
        # one book; the per-unit price is the mean of the selected hubs' 5%
        # prices weighted by each hub's order volume on that side.
        per_hub = {tid: ([], []) for tid in price_tids}
        for k in keys:
            per_type = {}
            for o in self._hub_orders(k, hub_names[k]) or []:
                if o["type_id"] in price_tids:
                    per_type.setdefault(o["type_id"], []).append(o)
            for tid, tos in per_type.items():
                bt, st = thresholds(tos)
                f = apply_filter(tos, bt, st)
                fb = [o for o in f if o["is_buy_order"]]
                fs = [o for o in f if not o["is_buy_order"]]
                b5 = five_pct(fb, True)
                s5 = five_pct(fs, False)
                if b5 is not None:
                    per_hub[tid][0].append((b5, sum(o["volume_remain"] for o in fb)))
                if s5 is not None:
                    per_hub[tid][1].append((s5, sum(o["volume_remain"] for o in fs)))

        def _mean(vals):
            w = sum(v for _, v in vals)
            return sum(p * v for p, v in vals) / w if w > 0 else 0.0
        prices = {tid: (_mean(b), _mean(s)) for tid, (b, s) in per_hub.items()}

        raw_ship = sum(q * data.volume.get(t, 0.0) for t, q in targets.items()) * rate
        material_value = sum(q * prices[t][1] for t, q in targets.items())
        # Shipping the raw materials also pays collateral on their value.
        raw_ship += material_value * tax
        excess = 0.0
        yields = {}
        for tid in sorted(price_tids, key=lambda t: data.names[t]):
            actual = produced.get(tid, 0)
            target = targets.get(tid)
            excess += max(actual - (target or 0), 0) * prices[tid][1]
            yields[data.names[tid]] = {
                "target": target, "actual": actual,
                "buy": _r2(actual * prices[tid][0]),
                "sell": _r2(actual * prices[tid][1]),
            }
        shipping = volume * rate
        collateral = items * tax
        return {
            "buy_list": buy_list,
            "total": _r2(items + shipping + collateral),
            "shipping": _r2(shipping),
            "collateral_tax": _r2(collateral),
            "items": _r2(items),
            "raw_ship": _r2(raw_ship),
            "material_value": _r2(material_value),
            "excess_value": _r2(excess),
            "yields": yields,
        }


# --------------------------------------------------------------------- HTTP
def _int_param(qs, name):
    vals = qs.get(name)
    if not vals:
        return None
    try:
        return int(vals[0])
    except ValueError:
        raise ApiError(400, "INVALID_FORMAT", "%s must be an integer" % name)


def _parse_id(seg, what):
    try:
        return int(seg)
    except ValueError:
        raise ApiError(404, "UNKNOWN_ITEMS", "unknown %s: %s" % (what, seg))


def _json_body(body):
    if not body:
        return {}
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise ApiError(400, "INVALID_FORMAT", "invalid JSON body: %s" % e)


def handle(market, method, path, qs, headers, body):
    """Dispatch a request. Returns (status, payload)."""
    parts = [p for p in path.split("/") if p]

    def opt(name, default=None):
        if name in qs and qs[name]:
            return qs[name][0]
        hv = headers.get(name) if headers is not None else None
        return hv if hv not in (None, "") else default

    if method == "POST" and parts == ["v1", "prices"]:
        n = market.ingest_prices(body, opt("market", "jita"), opt("mode", "replace"),
                                 opt("location_id"))
        return 200, {"status": "PRICES_UPDATED", "count": n}
    if method == "POST" and parts == ["v1", "stations"]:
        n = market.ingest_stations(body)
        return 200, {"status": "STATIONS_UPDATED", "count": n}
    if method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "market"]:
        rid = _parse_id(parts[2], "region")
        type_ids = None
        if "type_ids" in qs:
            type_ids = []
            raw = ",".join(qs["type_ids"])
            for t in [x.strip() for x in raw.split(",") if x.strip()]:
                tid = _parse_id(t, "type id")
                market._check_type(tid)
                type_ids.append(tid)
        hubs = _int_param(qs, "hubs")
        return 200, market.region_stats(rid, type_ids, hubs)
    if method == "GET" and len(parts) == 4 and parts[:2] == ["v1", "market"]:
        rid = _parse_id(parts[2], "region")
        tid = _parse_id(parts[3], "type id")
        return 200, market.type_stats(rid, tid)
    if method == "POST" and parts == ["v1", "config"]:
        cfg = rp.validate_config(_json_body(body))
        return 201, {"key": market.keys.create(cfg)}
    if method == "POST" and parts == ["v1", "reprocess"]:
        key = headers.get("X-API-Key") if headers is not None else None
        return 201, market.reprocess(_json_body(body), key)
    if method == "POST" and parts == ["v1", "compress"]:
        return 200, market.compress(_json_body(body))
    if method == "POST" and parts == ["v1", "volumes"]:
        n = market.ingest_volumes(body)
        return 200, {"status": "VOLUME_UPDATED", "count": n}
    if method == "POST" and parts == ["v1", "profit", "reprocess"]:
        key = headers.get("X-API-Key") if headers is not None else None
        return 200, market.profit_reprocess(_json_body(body), key)
    if method == "GET" and parts == ["v1", "profit", "haul"]:
        return 200, market.profit_haul(opt)
    if method == "POST" and parts == ["v1", "profit", "trade"]:
        return 200, market.profit_trade(_json_body(body))
    if method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "hub-compare"]:
        tid = _parse_id(parts[2], "type id")
        return 200, market.hub_compare(tid)
    raise ApiError(404, "NOT_FOUND", "no route for %s %s" % (method, path))


def make_handler(market):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _dispatch(self, method):
            u = urlparse(self.path)
            qs = parse_qs(u.query, keep_blank_values=True)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            try:
                status, payload = handle(market, method, u.path, qs, self.headers, body)
            except ApiError as e:
                status, payload = e.status, {"error": e.error, "details": e.details}
            except rp.ReprocessError as e:
                status, payload = e.status, e.payload
            except Exception as e:  # pragma: no cover
                status, payload = 500, {"error": "INTERNAL_ERROR", "details": str(e)}
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


def main(argv=None):
    p = argparse.ArgumentParser(description="Market tools API")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--address", default="0.0.0.0")
    p.add_argument("--sde", required=True)
    args = p.parse_args(argv)
    market = Market(SDE(args.sde))
    market.repro = rp.ReprocessData(args.sde, _read_sde_csv)
    server = ThreadingHTTPServer((args.address, args.port), make_handler(market))
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
