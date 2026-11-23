"""Market tooling HTTP API: price ingestion, books, quotes and hub comparison."""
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
from urllib.parse import parse_qs, urlsplit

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

    # ingestion
    def ingest_prices(self, rows, market, mode, location_id):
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
            ref = [o for o in tos if o["location_id"] == hub]
            views[tid] = TypeView(tos, ref if ref else None)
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
        hub = self.find_hub(orders)
        tos = [o for o in orders if o["type_id"] == type_id]
        ref = [o for o in tos if o["location_id"] == hub]
        view = TypeView(tos, ref if ref else None)
        return self._stats(self.sde.types[type_id], view)

    @staticmethod
    def _stats(name, view):
        sell_volume = sum(o["volume_remain"] for o in view.sells)
        buy_volume = sum(o["volume_remain"] for o in view.buys)
        sell_5 = pct5(view.sells, False)
        buy_5 = pct5(view.buys, True)
        total = sell_5 * sell_volume if sell_5 is not None else 0.0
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

    def hub_compare(self, type_id):
        if type_id not in self.sde.types:
            raise unknown(f"Unknown type id: {type_id}")
        with self.lock:
            books = {k: list(v.values()) for k, v in self.books.items()}
        orders = self.all_orders()
        result = {}
        any_data = False
        for hub, station_name in HUBS.items():
            loc = self.sde.station_by_name.get(station_name)
            hub_orders = {o["order_id"]: o for o in orders if o["location_id"] == loc}
            for o in books.get(hub, []):
                if o["location_id"] == loc or o["order_id"] not in hub_orders:
                    hub_orders.setdefault(o["order_id"], o)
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
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length > 0 else b""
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
                if method == "GET" and len(segs) == 3 and segs[:2] == ["v1", "hub-compare"]:
                    tid = self._id(segs[2], "type")
                    return self._send(200, market.hub_compare(tid))
                return self._send(404, {"error": "NOT_FOUND",
                                        "details": f"No route for {method} {parts.path}"})
            except ApiError as exc:
                return self._send(exc.status, {"error": exc.error, "details": exc.details})
            except Exception as exc:  # pragma: no cover
                return self._send(500, {"error": "INTERNAL_ERROR", "details": str(exc)})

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
