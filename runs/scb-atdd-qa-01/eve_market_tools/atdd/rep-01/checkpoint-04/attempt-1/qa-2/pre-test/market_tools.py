"""Market tooling HTTP API: prices, books, quotes, hub comparison and reprocessing."""
import argparse
import bz2
import csv
import gzip
import io
import json
import math
import os
import sys
import threading
import uuid
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import compress_solver
import profit

csv.field_size_limit(sys.maxsize)

PRICE_SCHEMA = {
    "order_id": "int",
    "duration": "int",
    "is_buy_order": "bool",
    "issued": "datetime",
    "location_id": "int",
    "min_volume": "int",
    "price": "float",
    "range": "str",
    "system_id": "int",
    "type_id": "int",
    "volume_remain": "int",
    "volume_total": "int",
}
STATION_SCHEMA = {"location_id": "int", "type": "str", "name": "str"}

HUBS = {
    "jita": "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
    "amarr": "Amarr VIII (Oris) - Emperor Family Academy",
    "dodixie": "Dodixie IX - Moon 20 - Federation Navy Assembly Plant",
    "rens": "Rens VI - Moon 8 - Brutor Tribe Treasury",
    "hek": "Hek VIII - Moon 12 - Boundless Creation Factory",
}

BILLION = 1_000_000_000.0


class ApiError(Exception):
    def __init__(self, status, error, details):
        super().__init__(details)
        self.status = status
        self.error = error
        self.details = details


def invalid(details):
    return ApiError(400, "INVALID_FORMAT", details)


def unknown(details):
    return ApiError(404, "UNKNOWN_ITEMS", details)


# ----------------------------------------------------------------- SDE

def _read_bz2_csv(path):
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


class SDE:
    def __init__(self, directory):
        self.types = {}
        for row in _read_bz2_csv(os.path.join(directory, "invTypes.csv.bz2")):
            self.types[int(row["typeID"])] = row["typeName"]
        self.regions = {}
        for row in _read_bz2_csv(os.path.join(directory, "mapRegions.csv.bz2")):
            self.regions[int(row["regionID"])] = row["regionName"]
        self.systems = {}  # system_id -> (name, region_id)
        self.system_by_name = {}
        for row in _read_bz2_csv(os.path.join(directory, "mapSolarSystems.csv.bz2")):
            sid = int(row["solarSystemID"])
            self.systems[sid] = (row["solarSystemName"], int(row["regionID"]))
            self.system_by_name[row["solarSystemName"]] = sid
        self.stations = {}  # station_id -> (name, system_id)
        self.station_by_name = {}
        for row in _read_bz2_csv(os.path.join(directory, "staStations.csv.bz2")):
            stid = int(row["stationID"])
            self.stations[stid] = (row["stationName"], int(row["solarSystemID"]))
            self.station_by_name[row["stationName"]] = stid
        self.jumps = {}  # system_id -> set of neighbouring system ids
        path = os.path.join(directory, "mapSolarSystemJumps.csv.bz2")
        if os.path.exists(path):
            for row in _read_bz2_csv(path):
                a, b = int(row["fromSolarSystemID"]), int(row["toSolarSystemID"])
                self.jumps.setdefault(a, set()).add(b)
                self.jumps.setdefault(b, set()).add(a)
        self._load_reprocessing(directory)

    def _load_reprocessing(self, directory):
        self.type_info = {}  # type_id -> (group_id, volume, portion_size)
        self.type_by_name = {}
        for row in _read_bz2_csv(os.path.join(directory, "invTypes.csv.bz2")):
            tid = int(row["typeID"])
            try:
                volume = float(row["volume"])
            except (TypeError, ValueError):
                volume = 0.0
            try:
                portion = max(int(float(row["portionSize"])), 1)
            except (TypeError, ValueError):
                portion = 1
            try:
                gid = int(row["groupID"])
            except (TypeError, ValueError):
                gid = None
            self.type_info[tid] = (gid, volume, portion)
            name = row["typeName"]
            # Prefer published types when names collide.
            if name not in self.type_by_name or row.get("published") == "1":
                self.type_by_name[name] = tid
        self.group_cat = {}
        self.group_name = {}
        path = os.path.join(directory, "invGroups.csv.bz2")
        if os.path.exists(path):
            for row in _read_bz2_csv(path):
                gid = int(row["groupID"])
                self.group_cat[gid] = int(row["categoryID"])
                self.group_name[gid] = row["groupName"]
        self.cat_name = {}
        path = os.path.join(directory, "invCategories.csv.bz2")
        if os.path.exists(path):
            for row in _read_bz2_csv(path):
                self.cat_name[int(row["categoryID"])] = row["categoryName"]
        self.materials = {}  # type_id -> [(material_id, qty)]
        path = os.path.join(directory, "invTypeMaterials.csv.bz2")
        if os.path.exists(path):
            for row in _read_bz2_csv(path):
                q = int(float(row["quantity"]))
                if q > 0:
                    self.materials.setdefault(int(row["typeID"]), []).append(
                        (int(row["materialTypeID"]), q))
        self.processing_skill = {}  # type_id -> skill type id (attribute 790)
        path = os.path.join(directory, "dgmTypeAttributes.csv.bz2")
        if os.path.exists(path):
            for row in _read_bz2_csv(path):
                if row["attributeID"] != "790":
                    continue
                val = row["valueFloat"] if row["valueFloat"] not in (None, "", "None") \
                    else row["valueInt"]
                try:
                    self.processing_skill[int(row["typeID"])] = int(float(val))
                except (TypeError, ValueError):
                    pass
        self.ship_volumes = {}
        path = os.path.join(directory, "ship_volumes.yaml")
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
                        pass

    def category_of(self, type_id):
        gid = self.type_info.get(type_id, (None, 0.0, 1))[0]
        return self.cat_name.get(self.group_cat.get(gid), "")

    def reprocess_class(self, type_id):
        gid = self.type_info.get(type_id, (None, 0.0, 1))[0]
        cat = self.category_of(type_id)
        gname = self.group_name.get(gid, "")
        if cat == "Asteroid":
            return "ore"
        if gname in ("Compressed Gas", "Harvestable Cloud"):
            return "gas"
        return "scrap"

    VARIANT_STEPS = ((1.00, "base"), (1.05, "plus5"), (1.10, "plus10"), (1.15, "plus15"))

    def ore_variant(self, type_id):
        """Classify an ore as base/plus5/plus10/plus15 by its yield relative to
        the base ore it is named after (e.g. 'Dense Veldspar' -> 'Veldspar')."""
        cache = self.__dict__.setdefault("_variant_cache", {})
        if type_id in cache:
            return cache[type_id]
        name = self.types.get(type_id, "")
        for prefix in ("Batch Compressed ", "Compressed "):
            if name.startswith(prefix):
                name = name[len(prefix):]
                break
        words = name.split()
        base_id = None
        for i in range(1, len(words)):
            cand = self.type_by_name.get(" ".join(words[i:]))
            if cand is not None and self.materials.get(cand):
                base_id = cand
                break
        result = "base"
        if base_id is not None:
            mine = dict(self.materials.get(type_id, []))
            base = dict(self.materials.get(base_id, []))
            ratios = [mine[m] / q for m, q in base.items() if q > 0 and m in mine]
            if ratios:
                ratio = sum(ratios) / len(ratios)
                result = min(self.VARIANT_STEPS, key=lambda s: abs(s[0] - ratio))[1]
        cache[type_id] = result
        return result

    def volume_of(self, type_id):
        gid, volume, _ = self.type_info.get(type_id, (None, 0.0, 1))
        if self.category_of(type_id) == "Ship":
            packaged = self.ship_volumes.get(self.group_name.get(gid, ""))
            if packaged is not None:
                return packaged
        return volume

    def portion_of(self, type_id):
        return self.type_info.get(type_id, (None, 0.0, 1))[2]

    def region_of_system(self, system_id):
        info = self.systems.get(system_id)
        return info[1] if info else None

    def system_from_structure_name(self, name):
        best = None
        for sep in (" - ", " "):
            idx = name.find(sep)
            while idx > 0:
                cand = name[:idx]
                if cand in self.system_by_name and (best is None or len(cand) > len(best)):
                    best = cand
                idx = name.find(sep, idx + 1)
        if best is None and name in self.system_by_name:
            best = name
        return self.system_by_name.get(best) if best else None


# ------------------------------------------------------------- parsing

def _parse_bool(v):
    s = v.strip().lower()
    if s in ("true", "1", "t", "yes", "y"):
        return True
    if s in ("false", "0", "f", "no", "n"):
        return False
    raise ValueError(f"not a boolean: {v!r}")


def _parse_dt(v):
    s = v.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _parse_int(v):
    s = v.strip()
    try:
        return int(s)
    except ValueError:
        f = float(s)
        if not f.is_integer():
            raise
        return int(f)


CONVERTERS = {
    "int": _parse_int,
    "float": lambda v: float(v.strip()),
    "bool": _parse_bool,
    "datetime": _parse_dt,
    "str": lambda v: v,
    "date": profit.parse_date,
}


def parse_gz_csv(body, schema):
    if not body:
        raise invalid("Request body is empty; expected gzipped CSV bytes")
    try:
        raw = gzip.decompress(body)
    except (OSError, EOFError, zlib.error) as exc:
        raise invalid(f"Could not decompress gzip body: {exc}")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise invalid(f"CSV is not valid UTF-8: {exc}")
    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        header = next(reader, None)
        if header is None:
            raise invalid("CSV is empty; missing header row")
        header = [h.strip() for h in header]
        expected = list(schema)
        if sorted(header) != sorted(expected) or len(set(header)) != len(header):
            missing = [c for c in expected if c not in header]
            extra = [c for c in header if c not in schema]
            raise invalid(
                f"CSV columns must exactly match {expected}; "
                f"missing={missing}, unexpected={extra}")
        rows = []
        for lineno, rec in enumerate(reader, start=2):
            if not rec or all(not c.strip() for c in rec):
                continue
            if len(rec) != len(header):
                raise invalid(
                    f"Line {lineno}: expected {len(header)} fields, got {len(rec)}")
            row = {}
            for col, val in zip(header, rec):
                try:
                    row[col] = CONVERTERS[schema[col]](val)
                except (ValueError, TypeError):
                    raise invalid(
                        f"Line {lineno}: column '{col}' value {val!r} is not a valid "
                        f"{schema[col]}")
            rows.append(row)
    except csv.Error as exc:
        raise invalid(f"CSV parse error: {exc}")
    return rows


# --------------------------------------------------------------- stats

def best_buy(orders):
    return max((o["price"] for o in orders), default=None)


def best_sell(orders):
    return min((o["price"] for o in orders), default=None)


def pct5(orders, is_buy):
    """Volume weighted price of the best 5% of volume."""
    ordered = sorted(orders, key=lambda o: o["price"], reverse=is_buy)
    total = sum(o["volume_remain"] for o in ordered)
    if total <= 0:
        return None
    target = total * 0.05
    acc_vol = 0.0
    acc_val = 0.0
    for o in ordered:
        remaining = target - acc_vol
        if remaining <= 0:
            break
        take = min(o["volume_remain"], remaining)
        acc_vol += take
        acc_val += take * o["price"]
    return acc_val / acc_vol if acc_vol else None


def rnd(v, nd=2):
    return None if v is None else round(v, nd)


class TypeView:
    """Outlier-filtered orders of one type, thresholds derived from reference orders."""

    def __init__(self, orders, reference=None):
        ref = reference if reference is not None else orders
        buys = [o for o in orders if o["is_buy_order"]]
        sells = [o for o in orders if not o["is_buy_order"]]
        ref_buy = best_buy([o for o in ref if o["is_buy_order"]])
        ref_sell = best_sell([o for o in ref if not o["is_buy_order"]])
        if ref_buy is None:
            ref_buy = best_buy(buys)
        if ref_sell is None:
            ref_sell = best_sell(sells)
        self.buy_threshold = ref_buy * 0.1 if ref_buy is not None else None
        self.sell_threshold = ref_sell * 10 if ref_sell is not None else None
        self.buys = [o for o in buys if o["price"] >= self.buy_threshold] if buys else []
        self.sells = [o for o in sells if o["price"] <= self.sell_threshold] if sells else []


# --------------------------------------------------------------- state

class Market:
    def __init__(self, sde):
        self.sde = sde
        self.lock = threading.Lock()
        self.books = {}  # market name -> {order_id: order}
        self.structures = {}  # location_id -> {"name", "type", "system_id"}
        self.api_keys = {}  # api key -> validated reprocessing config
        self.history = profit.History()
        self.effective_ts = None  # latest 'issued' of the last price upload

    # ingestion
    def ingest_prices(self, rows, market, mode, location_id):
        latest = max((r["issued"] for r in rows), default=None)
        if latest is not None:
            with self.lock:
                self.effective_ts = latest
        if location_id is not None:
            rows = [r for r in rows if r["location_id"] == location_id]
        with self.lock:
            if mode == "replace" or market not in self.books:
                book = {} if mode == "replace" else self.books.get(market, {})
            else:
                book = self.books[market]
            for r in rows:
                cur = book.get(r["order_id"])
                if cur is None or r["issued"] >= cur["issued"]:
                    book[r["order_id"]] = r
            self.books[market] = book
        return len(rows)

    def ingest_stations(self, rows):
        for r in rows:
            if r["type"] not in ("Structure", "Station"):
                raise invalid(
                    f"Station type must be 'Structure' or 'Station', got {r['type']!r}")
        with self.lock:
            for r in rows:
                system_id = None
                if r["location_id"] in self.sde.stations:
                    system_id = self.sde.stations[r["location_id"]][1]
                else:
                    system_id = self.sde.system_from_structure_name(r["name"])
                self.structures[r["location_id"]] = {
                    "name": r["name"], "type": r["type"], "system_id": system_id}
        return len(rows)

    # helpers
    def all_orders(self):
        merged = {}
        with self.lock:
            books = [list(b.values()) for b in self.books.values()]
        for book in books:
            for o in book:
                cur = merged.get(o["order_id"])
                if cur is None or o["issued"] > cur["issued"]:
                    merged[o["order_id"]] = o
        return list(merged.values())

    def order_region(self, o):
        region = self.sde.region_of_system(o["system_id"])
        if region is None:
            st = self.sde.stations.get(o["location_id"])
            if st:
                region = self.sde.region_of_system(st[1])
            else:
                s = self.structures.get(o["location_id"])
                if s and s["system_id"]:
                    region = self.sde.region_of_system(s["system_id"])
        return region

    def station_name(self, location_id):
        st = self.sde.stations.get(location_id)
        if st:
            return st[0]
        s = self.structures.get(location_id)
        if s:
            return s["name"]
        return str(location_id)

    def region_orders(self, region_id):
        return [o for o in self.all_orders() if self.order_region(o) == region_id]

    @staticmethod
    def find_hub(orders):
        counts = {}
        for o in orders:
            if not o["is_buy_order"]:
                counts[o["location_id"]] = counts.get(o["location_id"], 0) + 1
        if not counts:
            all_counts = {}
            for o in orders:
                all_counts[o["location_id"]] = all_counts.get(o["location_id"], 0) + 1
            counts = all_counts
        if not counts:
            return None
        return min(counts, key=lambda loc: (-counts[loc], loc))

    @staticmethod
    def by_type(orders):
        out = {}
        for o in orders:
            out.setdefault(o["type_id"], []).append(o)
        return out

    def filtered_region(self, orders, hub):
        """Return {type_id: TypeView} with thresholds based on hub prices."""
        views = {}
        for tid, tos in self.by_type(orders).items():
            # Outlier cut-offs use the region's highest buy / lowest sell.
            views[tid] = TypeView(tos)
        return views

    # queries
    def region_summary(self, region_id, type_ids=None, hubs=None):
        if region_id not in self.sde.regions:
            raise unknown(f"Unknown region id: {region_id}")
        if type_ids:
            bad = [t for t in type_ids if t not in self.sde.types]
            if bad:
                raise unknown(f"Unknown type ids: {', '.join(map(str, bad))}")
        orders = self.region_orders(region_id)
        hub = self.find_hub(orders)
        views = self.filtered_region(orders, hub)
        sells = [o for v in views.values() for o in v.sells]
        buys = [o for v in views.values() for o in v.buys]
        result = {
            "name": self.sde.regions[region_id],
            "sell_orders": len(sells),
            "buy_orders": len(buys),
            "sell_value": rnd(sum(o["price"] * o["volume_remain"] for o in sells) / BILLION),
            "buy_value": rnd(sum(o["price"] * o["volume_remain"] for o in buys) / BILLION),
            "unique_items": len(views),
        }
        if type_ids:
            types = {}
            for tid in type_ids:
                view = views.get(tid)
                if view is None:
                    entry = {"buy": None, "sell": None, "split": None,
                             "buy_orders": 0, "sell_orders": 0}
                else:
                    hub_buys = [o for o in view.buys if o["location_id"] == hub]
                    hub_sells = [o for o in view.sells if o["location_id"] == hub]
                    b = best_buy(hub_buys)
                    s = best_sell(hub_sells)
                    split = (b + s) / 2 if b is not None and s is not None else None
                    entry = {"buy": rnd(b), "sell": rnd(s), "split": rnd(split),
                             "buy_orders": len(view.buys),
                             "sell_orders": len(view.sells)}
                types[self.sde.types[tid]] = entry
            result["types"] = types
        if hubs is not None:
            per_loc = {}
            for o in sells:
                agg = per_loc.setdefault(o["location_id"], [0, 0.0])
                agg[0] += 1
                agg[1] += o["price"] * o["volume_remain"]
            ranked = sorted(per_loc.items(), key=lambda kv: (-kv[1][0], kv[0]))
            result["hubs"] = [
                {"station": self.station_name(loc), "orders": cnt,
                 "sell_value": rnd(val / BILLION)}
                for loc, (cnt, val) in ranked[:max(hubs, 0)]
            ]
        return result

    def type_detail(self, region_id, type_id):
        if region_id not in self.sde.regions:
            raise unknown(f"Unknown region id: {region_id}")
        if type_id not in self.sde.types:
            raise unknown(f"Unknown type id: {type_id}")
        orders = self.region_orders(region_id)
        tos = [o for o in orders if o["type_id"] == type_id]
        view = TypeView(tos)
        return self._stats(self.sde.types[type_id], view)

    @staticmethod
    def _stats(name, view):
        sell_volume = sum(o["volume_remain"] for o in view.sells)
        buy_volume = sum(o["volume_remain"] for o in view.buys)
        sell_5 = pct5(view.sells, False)
        buy_5 = pct5(view.buys, True)
        total = sell_5 * sell_volume / BILLION if sell_5 is not None else 0.0
        return {
            "name": name,
            "buy": rnd(best_buy(view.buys)),
            "sell": rnd(best_sell(view.sells)),
            "buy_5pct": rnd(buy_5),
            "sell_5pct": rnd(sell_5),
            "buy_orders": len(view.buys),
            "sell_orders": len(view.sells),
            "buy_threshold": rnd(view.buy_threshold),
            "sell_threshold": rnd(view.sell_threshold),
            "buy_volume": buy_volume,
            "sell_volume": sell_volume,
            "total_value": rnd(total),
        }

    # reprocessing
    def create_api_key(self, config):
        key = uuid.uuid4().hex
        with self.lock:
            self.api_keys[key] = config
        return key

    def get_api_key(self, key):
        with self.lock:
            return self.api_keys.get(key)

    def hub_prices(self, hub, all_orders=None):
        """{type_id: (buy, sell, buy_5pct, sell_5pct)} at the hub station, or None.

        All four prices come from the hub station's own (outlier-filtered)
        orders, matching /v1/hub-compare."""
        loc = self.sde.station_by_name.get(HUBS[hub])
        if all_orders is None:
            all_orders = self.all_orders()
        st = self.sde.stations.get(loc)
        hub_system = st[1] if st else None
        # QA round 3: hub prices cover every order in the hub's solar system
        # (the hub station plus any other location in that system).
        orders = [o for o in all_orders
                  if o["location_id"] == loc
                  or (hub_system is not None and o["system_id"] == hub_system)]
        if not orders:
            return None
        out = {}
        for tid, tos in self.by_type(orders).items():
            view = TypeView(tos)
            out[tid] = (best_buy(view.buys), best_sell(view.sells),
                        pct5(view.buys, True), pct5(view.sells, False))
        return out

    def default_hub_prices(self):
        """Prices of the first hub station with data (Jita first), or None."""
        all_orders = self.all_orders()
        for hub in HUBS:
            prices = self.hub_prices(hub, all_orders)
            if prices is not None:
                return prices
        # No hub has data: price from every loaded order.
        if not all_orders:
            return None
        out = {}
        for tid, tos in self.by_type(all_orders).items():
            view = TypeView(tos)
            out[tid] = (best_buy(view.buys), best_sell(view.sells),
                        pct5(view.buys, True), pct5(view.sells, False))
        return out

    def reprocess_prices(self, hub):
        """{type_id: (buy, sell, buy_5pct, sell_5pct)} for /v1/reprocess, or None.

        Only a named hub is priced (``market`` omitted/null -> None, QA cp4
        round 1). Best buy/sell come from the hub (its station and system);
        the 5% depth is the hub station's own outlier-filtered book (falling
        back to the orders used for best prices). When the hub has no orders,
        the first other hub with data is used, then every loaded order."""
        if hub is None:
            return None
        all_orders = self.all_orders()
        if not all_orders:
            return None
        chain = [hub] + [h for h in HUBS if h != hub]
        best, used = None, None
        for h in chain:
            best = self.hub_prices(h, all_orders)
            if best is not None:
                used = h
                break
        if best is None:
            out = {}
            for tid, tos in self.by_type(all_orders).items():
                view = TypeView(tos)
                out[tid] = (best_buy(view.buys), best_sell(view.sells),
                            pct5(view.buys, True), pct5(view.sells, False))
            return out
        loc = self.sde.station_by_name.get(HUBS[used])
        station = self.by_type([o for o in all_orders if o["location_id"] == loc])
        out = {}
        for tid, (b, s, b5, s5) in best.items():
            tos = station.get(tid)
            if tos:
                view = TypeView(tos)
                sb5 = pct5(view.buys, True)
                ss5 = pct5(view.sells, False)
                b5 = sb5 if sb5 is not None else b5
                s5 = ss5 if ss5 is not None else s5
            out[tid] = (b, s, b5, s5)
        return out

    def reprocess_request(self, body, api_key):
        if not isinstance(body, dict):
            raise invalid("Request body must be a JSON object")
        items = body.get("items")
        if not isinstance(items, dict) or not items:
            raise invalid("'items' must be a non-empty object of item name to quantity")
        for name, qty in items.items():
            if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
                raise invalid(f"Quantity for {name!r} must be a positive integer")
        eff_in = body.get("efficiency")
        if eff_in is None:
            eff_in = {}
        if not isinstance(eff_in, dict):
            raise invalid("'efficiency' must be an object")
        efficiency = dict(DEFAULT_EFFICIENCY)
        for k, v in eff_in.items():
            if k not in efficiency:
                raise invalid(f"Unknown efficiency key {k!r}")
            if v is None:
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                raise invalid(f"efficiency.{k} must be a number between 0 and 1")
            efficiency[k] = float(v)
        drill = body.get("drill_down", False)
        if drill is None:
            drill = False
        if not isinstance(drill, bool):
            raise invalid("'drill_down' must be a boolean")
        hub = None  # None -> first hub station with data (Jita first)
        if "market" in body:
            mkt = body["market"]
            if mkt is None:
                hub = None  # null falls back to the default hub (QA rounds 1-2)
            elif isinstance(mkt, str) and mkt.strip().lower() in HUBS:
                hub = mkt.strip().lower()
            else:
                raise invalid(f"'market' must be one of {[h.title() for h in HUBS]} or null")

        config = None
        if api_key is not None:
            config = self.get_api_key(api_key.strip())
            if config is None:
                raise ApiError(401, "BAD_API_KEY", None)

        unknown_names = sorted(n for n in items if n not in self.sde.type_by_name)
        if unknown_names:
            raise unknown(unknown_names)

        inputs = {}
        for name, qty in items.items():
            tid = self.sde.type_by_name[name]
            inputs[tid] = inputs.get(tid, 0) + qty

        yields = Yields(self.sde, efficiency=efficiency, config=config)
        products = reprocess(self.sde, inputs, yields, drill)
        prices = self.reprocess_prices(hub)

        def summary(stock):
            vol = sum(q * self.sde.volume_of(t) for t, q in stock.items())
            res = {"volume": round(vol, 2), "buy": None, "sell": None,
                   "buy_5pct": None, "sell_5pct": None}
            if prices is not None:
                for i, k in enumerate(("buy", "sell", "buy_5pct", "sell_5pct")):
                    total = 0.0
                    for t, q in stock.items():
                        p = prices.get(t, (None,) * 4)[i]
                        if p is not None:
                            total += p * q
                    res[k] = round(total, 2)
            return res

        out_products = {}
        for tid in sorted(products, key=lambda t: self.sde.types.get(t, "")):
            qty = products[tid]
            entry = {"quantity": qty,
                     "volume": round(qty * self.sde.volume_of(tid), 2),
                     "buy": None, "sell": None}
            if prices is not None:
                p = prices.get(tid)
                if p is not None:
                    entry["buy"] = rnd(p[0] * qty) if p[0] is not None else None
                    entry["sell"] = rnd(p[1] * qty) if p[1] is not None else None
            out_products[self.sde.types.get(tid, str(tid))] = entry
        return {
            "inputs": summary(inputs),
            "outputs": summary(products),
            "yields": yields.report(),
            "products": out_products,
        }

    # ----------------------------------------------------------- compress

    def compress_request(self, body):
        if not isinstance(body, dict):
            raise invalid("Request body must be a JSON object")
        materials = body.get("materials")
        if not isinstance(materials, dict) or not materials:
            raise invalid("'materials' must be a non-empty object of name to quantity")
        for name, qty in materials.items():
            if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
                raise invalid(f"Quantity for {name!r} must be a positive integer")
        hubs_in = body.get("hubs")
        if hubs_in is None:
            hubs_in = ["jita"]
        if isinstance(hubs_in, str):
            hubs_in = [hubs_in]
        if not isinstance(hubs_in, list) or not hubs_in:
            raise invalid("'hubs' must be a non-empty list of hub names")
        hubs = []
        for h in hubs_in:
            if not isinstance(h, str) or h.strip().lower() not in HUBS:
                raise invalid(f"Unknown hub {h!r}; expected one of {list(HUBS)}")
            if h.strip().lower() not in hubs:
                hubs.append(h.strip().lower())

        def number(key, default):
            v = body.get(key, default)
            if v is None:
                v = default
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                raise invalid(f"'{key}' must be a non-negative number")
            return float(v)

        cost_per_m3 = number("cost_per_m3", 0.0)
        tax_rate = number("collateral_tax", 0.0)
        eff_in = body.get("efficiencies") or {}
        if not isinstance(eff_in, dict):
            raise invalid("'efficiencies' must be an object")
        efficiency = dict(DEFAULT_EFFICIENCY)
        for k, v in eff_in.items():
            if v is None:
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                raise invalid(f"efficiencies.{k} must be a number between 0 and 1")
            efficiency[k] = float(v)
        var_in = body.get("ore_variants") or {}
        if not isinstance(var_in, dict):
            raise invalid("'ore_variants' must be an object")
        variants = {"base": True, "plus5": True, "plus10": True, "plus15": True}
        for k, v in var_in.items():
            if k not in variants:
                raise invalid(f"Unknown ore variant {k!r}")
            if v is None:
                continue
            if not isinstance(v, bool):
                raise invalid(f"ore_variants.{k} must be a boolean")
            variants[k] = v

        unknown_names = sorted(n for n in materials if n not in self.sde.type_by_name)
        if unknown_names:
            raise unknown(unknown_names)
        targets = {self.sde.type_by_name[n]: q for n, q in materials.items()}

        # Sell orders in the selected hubs (hub station + hub system).
        all_orders = self.all_orders()
        hub_orders = []
        for h in hubs:
            loc = self.sde.station_by_name.get(HUBS[h])
            st = self.sde.stations.get(loc)
            hub_system = st[1] if st else None
            for o in all_orders:
                if o["is_buy_order"] or o["volume_remain"] <= 0:
                    continue
                if o["location_id"] == loc or (hub_system is not None
                                               and o["system_id"] == hub_system):
                    hub_orders.append(o)
        seen = set()
        by_type = {}
        for o in hub_orders:
            if o["order_id"] in seen:
                continue
            seen.add(o["order_id"])
            by_type.setdefault(o["type_id"], []).append(o)

        candidates = []
        for tid, orders in by_type.items():
            cls = self.sde.reprocess_class(tid)
            if cls not in ("ore", "gas"):
                continue
            mats = self.sde.materials.get(tid)
            if not mats or not any(m in targets for m, _ in mats):
                continue
            if cls == "ore" and not variants.get(self.sde.ore_variant(tid), True):
                continue
            portion = self.sde.portion_of(tid)
            eff = efficiency.get(cls, DEFAULT_EFFICIENCY[cls])
            unit_vol = self.sde.volume_of(tid)
            orders = sorted(orders, key=lambda o: (o["price"], o["order_id"]))
            segments = []
            total_units = 0
            for o in orders:
                vol = int(o["volume_remain"])
                total_units += vol
                per_portion = (o["price"] * (1 + tax_rate) + unit_vol * cost_per_m3) * portion
                segments.append((per_portion, vol / portion))
            cap = total_units // portion
            if cap <= 0:
                continue
            yields = {}
            for m, q in mats:
                yields[m] = yields.get(m, 0.0) + q * eff
            cand = compress_solver.Candidate(tid, yields, segments, cap)
            cand.orders = orders
            cand.portion = portion
            cand.unit_vol = unit_vol
            cand.cls = cls
            cand.eff = eff
            candidates.append(cand)
        candidates.sort(key=lambda c: c.key)
        if not candidates:
            raise ApiError(404, "NO_CANDIDATES",
                           "No ore or gas with sell orders in the selected hubs "
                           "yields the requested materials")
        missing = sorted(self.sde.types[t] for t in targets
                         if not any(t in c.yields for c in candidates))
        if missing:
            raise ApiError(400, "INFEASIBLE",
                           f"No candidate yields: {', '.join(missing)}")
        portions = compress_solver.solve(candidates, targets)
        if portions is None:
            raise ApiError(400, "INFEASIBLE",
                           "Available market volume cannot meet the material targets")

        buy_list = {}
        items_cost = 0.0
        total_volume = 0.0
        produced = {}
        for cand, n in zip(candidates, portions):
            if n <= 0:
                continue
            units = n * cand.portion
            left = units
            purchases = {}
            cost = 0.0
            for o in cand.orders:
                if left <= 0:
                    break
                take = min(int(o["volume_remain"]), left)
                left -= take
                name = self.station_name(o["location_id"])
                p = purchases.setdefault(name, {"quantity": 0, "total": 0.0})
                p["quantity"] += take
                p["total"] += take * o["price"]
                cost += take * o["price"]
            vol = units * cand.unit_vol
            items_cost += cost
            total_volume += vol
            for m in cand.yields:
                produced[m] = produced.get(m, 0) + compress_solver.item_yield(cand, m, n)
            buy_list[self.sde.types[cand.key]] = {
                "quantity": units,
                "cost": round(cost, 2),
                "volume": round(vol, 4),
                "category": cand.cls,
                "purchases": {
                    name: {"quantity": p["quantity"], "total": round(p["total"], 2),
                           "avg_price": round(p["total"] / p["quantity"], 2)}
                    for name, p in sorted(purchases.items())
                },
            }

        # Material prices: first selected hub with a price, then any hub.
        price_maps = [self.hub_prices(h, all_orders) for h in hubs]
        price_maps += [self.hub_prices(h, all_orders) for h in HUBS if h not in hubs]

        def price_of(tid, idx):
            for pm in price_maps:
                if pm and tid in pm and pm[tid][idx] is not None:
                    return pm[tid][idx]
            return None

        yields_out = {}
        excess_value = 0.0
        material_value = 0.0
        raw_ship = 0.0
        for tid, qty in targets.items():
            raw_ship += qty * self.sde.volume_of(tid) * cost_per_m3
            sell = price_of(tid, 3)
            material_value += qty * (sell or 0.0)
        for tid in sorted(set(produced) | set(targets), key=lambda t: self.sde.types[t]):
            actual = int(produced.get(tid, 0))
            target = targets.get(tid)
            buy, sell = price_of(tid, 2), price_of(tid, 3)
            excess = max(actual - (target or 0), 0)
            excess_value += excess * (sell or 0.0)
            yields_out[self.sde.types[tid]] = {
                "target": target,
                "actual": actual,
                "buy": None if buy is None else round(actual * buy, 2),
                "sell": None if sell is None else round(actual * sell, 2),
            }
        # Shipping the raw materials also pays collateral on their value.
        raw_ship += material_value * tax_rate
        shipping = total_volume * cost_per_m3
        tax = items_cost * tax_rate
        return {
            "buy_list": buy_list,
            "total": round(items_cost + shipping + tax, 2),
            "shipping": round(shipping, 2),
            "collateral_tax": round(tax, 2),
            "items": round(items_cost, 2),
            "raw_ship": round(raw_ship, 2),
            "material_value": round(material_value, 2),
            "excess_value": round(excess_value, 2),
            "yields": yields_out,
        }

    def hub_compare(self, type_id):
        if type_id not in self.sde.types:
            raise unknown(f"Unknown type id: {type_id}")
        orders = self.all_orders()
        result = {}
        any_data = False
        for hub, station_name in HUBS.items():
            loc = self.sde.station_by_name.get(station_name)
            # Only orders placed at the hub station itself count.
            hub_orders = {o["order_id"]: o for o in orders if o["location_id"] == loc}
            if not hub_orders:
                continue
            any_data = True
            tos = [o for o in hub_orders.values() if o["type_id"] == type_id]
            keys = ["sell", "buy", "sell_volume", "buy_volume", "value",
                    "sell_5pct", "buy_5pct"]
            if not tos:
                for k in keys:
                    result[f"{hub}_{k}"] = None
                continue
            view = TypeView(tos)
            sell_volume = sum(o["volume_remain"] for o in view.sells)
            buy_volume = sum(o["volume_remain"] for o in view.buys)
            sell_5 = pct5(view.sells, False)
            buy_5 = pct5(view.buys, True)
            result[f"{hub}_sell"] = rnd(best_sell(view.sells))
            result[f"{hub}_buy"] = rnd(best_buy(view.buys))
            result[f"{hub}_sell_volume"] = sell_volume
            result[f"{hub}_buy_volume"] = buy_volume
            result[f"{hub}_value"] = (
                rnd(sell_5 * sell_volume / BILLION) if sell_5 is not None else None)
            result[f"{hub}_sell_5pct"] = rnd(sell_5)
            result[f"{hub}_buy_5pct"] = rnd(buy_5)
        if not any_data:
            raise ApiError(404, "NO_PRICE_DATA",
                           "No price data is loaded for any of the main market hubs")
        return result


# --------------------------------------------------------- reprocessing

STRUCTURE_SM = {"npc_station": 0.0, "citadel": 0.0, "athanor": 0.02, "tatara": 0.055}
RIG_RM = {None: 0, "t1": 1, "t2": 3}
SECURITY_SEC = {"highsec": 0.0, "lowsec": 0.06, "nullsec": 0.12}
IMPLANT_IM = {None: 0.0, "RX-801": 0.01, "RX-802": 0.02, "RX-804": 0.04}
DEFAULT_EFFICIENCY = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}
SCRAP_SKILL = "Scrapmetal Processing"
EPS = 1e-6


class ConfigError(Exception):
    def __init__(self, path, message):
        super().__init__(message)
        self.path = path
        self.message = message


def _enum(value, allowed, path, label):
    if value is not None and not isinstance(value, str):
        raise ConfigError(path, f"{label} must be one of {list(allowed)}")
    if value not in allowed:
        raise ConfigError(path, f"Invalid {label} {value!r}; expected one of "
                                f"{[a for a in allowed]}")
    return value


def validate_config(body):
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise ConfigError("", "Configuration body must be a JSON object")
    structure = body.get("structure")
    if structure is None:
        structure = {}
    if not isinstance(structure, dict):
        raise ConfigError("structure", "structure must be an object")
    stype = structure.get("type")
    stype = "npc_station" if stype is None else stype
    _enum(stype, list(STRUCTURE_SM), "structure.type", "structure type")
    rig = structure.get("rig")
    _enum(rig, list(RIG_RM), "structure.rig", "rig")
    if stype == "npc_station" and rig is not None:
        raise ConfigError("structure.rig", "npc_station cannot have a rig; use null")
    sec = structure.get("security")
    sec = "highsec" if sec is None else sec
    _enum(sec, list(SECURITY_SEC), "structure.security", "security")
    skills = body.get("skills")
    if skills is None:
        skills = {}
    if not isinstance(skills, dict):
        raise ConfigError("skills", "skills must be an object of skill name to level")
    clean_skills = {}
    for name, level in skills.items():
        if level is None:
            level = 0
        if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 5:
            raise ConfigError(f"skills.{name}",
                              f"Skill level for {name!r} must be an integer 0-5")
        clean_skills[name] = level
    implant = body.get("implant")
    _enum(implant, list(IMPLANT_IM), "implant", "implant")
    sales_tax = body.get("sales_tax")
    if sales_tax is not None:
        if isinstance(sales_tax, bool) or not isinstance(sales_tax, (int, float)) \
                or not 0 <= sales_tax < 100:
            raise ConfigError("sales_tax", "sales_tax must be a number in [0, 1)")
        if sales_tax >= 1:
            sales_tax = sales_tax / 100.0
    return {"type": stype, "rig": rig, "security": sec,
            "skills": clean_skills, "implant": implant, "sales_tax": sales_tax}


class Yields:
    """Yield multipliers per item, from explicit efficiencies or an API key config."""

    def __init__(self, sde, efficiency=None, config=None):
        self.sde = sde
        self.efficiency = efficiency
        self.config = config
        self.used = {}

    def _config_ore(self, type_id):
        c = self.config
        skills = c["skills"]
        op = 0
        skill_id = self.sde.processing_skill.get(type_id)
        if skill_id is not None:
            op = skills.get(self.sde.types.get(skill_id, ""), 0)
        y = ((50 + RIG_RM[c["rig"]]) * (1 + SECURITY_SEC[c["security"]])
             * (1 + STRUCTURE_SM[c["type"]])
             * (1 + skills.get("Reprocessing", 0) * 0.03)
             * (1 + skills.get("Reprocessing Efficiency", 0) * 0.02)
             * (1 + op * 0.02) * (1 + IMPLANT_IM[c["implant"]]))
        return round(y, 2) / 100.0

    def _config_scrap(self):
        return min(50 + self.config["skills"].get(SCRAP_SKILL, 0), 55) / 100.0

    def for_type(self, type_id):
        cls = self.sde.reprocess_class(type_id)
        if self.config is None:
            mult = self.efficiency[cls]
        elif cls == "scrap":
            mult = self._config_scrap()
        else:
            mult = self._config_ore(type_id)
        prev = self.used.get(cls)
        if prev is None or mult < prev:
            self.used[cls] = mult
        return mult

    def report(self):
        out = {}
        for cls in ("ore", "gas", "scrap"):
            if cls in self.used:
                out[cls] = round(self.used[cls], 6)
            elif self.config is None:
                out[cls] = self.efficiency[cls]
            elif cls == "scrap":
                out[cls] = round(self._config_scrap(), 6)
            else:
                out[cls] = round(self._config_ore(None), 6)
        return out


def _reprocess_pass(sde, items, yields):
    """Reprocess full portions of each item once. Returns (products, changed)."""
    products = {}
    changed = False
    for tid, qty in items.items():
        mats = sde.materials.get(tid)
        portion = sde.portion_of(tid)
        portions = qty // portion
        if not mats or portions <= 0:
            products[tid] = products.get(tid, 0) + qty
            continue
        changed = True
        leftover = qty - portions * portion
        if leftover:
            products[tid] = products.get(tid, 0) + leftover
        mult = yields.for_type(tid)
        for mid, mq in mats:
            out = int(math.floor(mq * portions * mult + EPS))
            if out > 0:
                products[mid] = products.get(mid, 0) + out
    return products, changed


def reprocess(sde, items, yields, drill_down):
    products, _ = _reprocess_pass(sde, items, yields)
    if drill_down:
        for _ in range(100):
            todo = {t: q for t, q in products.items()
                    if sde.materials.get(t) and q >= sde.portion_of(t)}
            if not todo:
                break
            rest = {t: q for t, q in products.items() if t not in todo}
            new, _ = _reprocess_pass(sde, todo, yields)
            for t, q in new.items():
                rest[t] = rest.get(t, 0) + q
            products = rest
    return products


# ---------------------------------------------------------------- HTTP

def _parse_int_param(value, name):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ApiError(400, "INVALID_FORMAT", f"Parameter '{name}' must be an integer")


def make_handler(market):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet
            pass

        def _send(self, status, payload):
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _option(self, query, name):
            if name in query and query[name]:
                return query[name][-1]
            for h in (name, "x-" + name, "x-" + name.replace("_", "-"),
                      name.replace("_", "-")):
                v = self.headers.get(h)
                if v is not None:
                    return v
            return None

        def _dispatch(self, method):
            parts = urlsplit(self.path)
            query = parse_qs(parts.query, keep_blank_values=True)
            segs = [s for s in parts.path.split("/") if s]
            body = b""
            if method == "POST":
                body = self._read_body()
            try:
                if method == "POST" and segs == ["v1", "prices"]:
                    mkt = (self._option(query, "market") or "jita").strip() or "jita"
                    mode = (self._option(query, "mode") or "replace").strip().lower()
                    if mode not in ("replace", "append"):
                        raise invalid("mode must be 'replace' or 'append'")
                    loc = self._option(query, "location_id")
                    loc = _parse_int_param(loc, "location_id") if loc not in (None, "") else None
                    rows = parse_gz_csv(body, PRICE_SCHEMA)
                    count = market.ingest_prices(rows, mkt, mode, loc)
                    return self._send(200, {"status": "PRICES_UPDATED", "count": count})
                if method == "POST" and segs == ["v1", "stations"]:
                    rows = parse_gz_csv(body, STATION_SCHEMA)
                    count = market.ingest_stations(rows)
                    return self._send(200, {"status": "STATIONS_UPDATED", "count": count})
                if method == "GET" and len(segs) == 3 and segs[:2] == ["v1", "market"]:
                    region = self._id(segs[2], "region")
                    type_ids = None
                    raw = query.get("type_ids")
                    if raw:
                        type_ids = []
                        for chunk in raw:
                            for t in chunk.split(","):
                                if t.strip():
                                    type_ids.append(self._id(t.strip(), "type"))
                    hubs = None
                    if "hubs" in query:
                        hubs = _parse_int_param(query["hubs"][-1], "hubs")
                    return self._send(200, market.region_summary(region, type_ids, hubs))
                if method == "GET" and len(segs) == 4 and segs[:2] == ["v1", "market"]:
                    region = self._id(segs[2], "region")
                    tid = self._id(segs[3], "type")
                    return self._send(200, market.type_detail(region, tid))
                if method == "POST" and segs == ["v1", "reprocess"]:
                    payload = self._json(body)
                    api_key = self.headers.get("X-API-Key")
                    return self._send(201, market.reprocess_request(payload, api_key))
                if method == "POST" and segs == ["v1", "compress"]:
                    payload = self._json(body)
                    return self._send(200, market.compress_request(payload))
                if method == "POST" and segs == ["v1", "config"]:
                    payload = self._json(body, allow_empty=True)
                    try:
                        config = validate_config(payload)
                    except ConfigError as exc:
                        return self._send(404, {"code": "INVALID_VALUE",
                                                "path": exc.path,
                                                "message": exc.message})
                    return self._send(201, {"key": market.create_api_key(config)})
                if method == "POST" and segs == ["v1", "volumes"]:
                    rows = parse_gz_csv(body, profit.VOLUME_SCHEMA)
                    with market.lock:
                        count = market.history.ingest(rows)
                    return self._send(200, {"status": "VOLUME_UPDATED", "count": count})
                if segs[:2] == ["v1", "profit"] and len(segs) == 3:
                    config = self._api_config()
                    if method == "POST" and segs[2] == "reprocess":
                        return self._send(200, profit.profit_reprocess(
                            market, HUBS, self._json(body), config,
                            lambda c: Yields(market.sde, config=c)._config_scrap()))
                    if method == "GET" and segs[2] == "haul":
                        params = {k: v[-1] for k, v in query.items() if v}
                        return self._send(200, profit.profit_haul(market, HUBS, params, config))
                    if method == "POST" and segs[2] == "trade":
                        return self._send(200, profit.profit_trade(
                            market, HUBS, self._json(body), config))
                if method == "GET" and len(segs) == 3 and segs[:2] == ["v1", "hub-compare"]:
                    tid = self._id(segs[2], "type")
                    return self._send(200, market.hub_compare(tid))
                return self._send(404, {"error": "NOT_FOUND",
                                        "details": f"No route for {method} {parts.path}"})
            except profit.ProfitError as exc:
                return self._send(400, {"error": "INVALID_VALUE", "details": exc.details})
            except ApiError as exc:
                if exc.error == "BAD_API_KEY":
                    return self._send(401, {"code": "BAD_API_KEY"})
                return self._send(exc.status, {"error": exc.error, "details": exc.details})
            except Exception as exc:  # pragma: no cover
                return self._send(500, {"error": "INTERNAL_ERROR", "details": str(exc)})

        def _read_body(self):
            """Read a request body sent with Content-Length or chunked encoding."""
            te = (self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in te:
                chunks = []
                while True:
                    line = self.rfile.readline(65537)
                    if not line:
                        break
                    size_str = line.split(b";", 1)[0].strip()
                    if not size_str:
                        continue
                    try:
                        size = int(size_str, 16)
                    except ValueError:
                        break
                    if size == 0:
                        # Consume optional trailers up to the blank line.
                        while True:
                            trailer = self.rfile.readline(65537)
                            if not trailer or trailer in (b"\r\n", b"\n"):
                                break
                        break
                    chunks.append(self.rfile.read(size))
                    self.rfile.readline(65537)  # CRLF after chunk data
                return b"".join(chunks)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            return self.rfile.read(length) if length > 0 else b""

        def _api_config(self):
            api_key = self.headers.get("X-API-Key")
            if api_key is None or not api_key.strip():
                return None
            config = market.get_api_key(api_key.strip())
            if config is None:
                raise ApiError(401, "BAD_API_KEY", "Unknown API key")
            return config

        @staticmethod
        def _json(body, allow_empty=False):
            if not body.strip():
                if allow_empty:
                    return {}
                raise invalid("Request body must be JSON")
            try:
                return json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise invalid(f"Request body is not valid JSON: {exc}")

        @staticmethod
        def _id(value, kind):
            try:
                return int(value)
            except ValueError:
                raise unknown(f"Unknown {kind}: {value}")

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(description="Market tools API")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--address", default="127.0.0.1")
    parser.add_argument("--sde", required=True)
    args = parser.parse_args(argv)
    sde = SDE(args.sde)
    market = Market(sde)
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
