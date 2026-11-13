"""Market tooling API server (stdlib only).

Run: python market_tools.py --sde sde/ [--port 8000] [--address 0.0.0.0]
"""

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

PRICE_COLUMNS = [
    "order_id",
    "duration",
    "is_buy_order",
    "issued",
    "location_id",
    "min_volume",
    "price",
    "range",
    "system_id",
    "type_id",
    "volume_remain",
    "volume_total",
]
STATION_COLUMNS = ["location_id", "type", "name"]

MAIN_HUBS = {
    "jita": "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
    "amarr": "Amarr VIII (Oris) - Emperor Family Academy",
    "dodixie": "Dodixie IX - Moon 20 - Federation Navy Assembly Plant",
    "rens": "Rens VI - Moon 8 - Brutor Tribe Treasury",
    "hek": "Hek VIII - Moon 12 - Boundless Creation Factory",
}

BUY_OUTLIER_FACTOR = 0.1
SELL_OUTLIER_FACTOR = 10.0


class ApiError(Exception):
    def __init__(self, status, error, details):
        super().__init__(details)
        self.status = status
        self.error = error
        self.details = details


# --------------------------------------------------------------------- SDE


def _read_bz2_csv(path):
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


class SDE:
    def __init__(self, directory):
        self.types = {}
        self.type_by_name = {}
        self.regions = {}
        self.region_by_name = {}
        self.systems = {}  # id -> (name, region_id)
        self.system_by_name = {}
        self.stations = {}  # id -> (name, system_id, region_id)
        self.station_by_name = {}

        for row in _read_bz2_csv(os.path.join(directory, "invTypes.csv.bz2")):
            tid = int(row["typeID"])
            name = row["typeName"]
            self.types[tid] = name
            self.type_by_name.setdefault(name.lower(), tid)
        for row in _read_bz2_csv(os.path.join(directory, "mapRegions.csv.bz2")):
            rid = int(row["regionID"])
            self.regions[rid] = row["regionName"]
            self.region_by_name[row["regionName"].lower()] = rid
        for row in _read_bz2_csv(os.path.join(directory, "mapSolarSystems.csv.bz2")):
            sid = int(row["solarSystemID"])
            self.systems[sid] = (row["solarSystemName"], int(row["regionID"]))
            self.system_by_name[row["solarSystemName"].lower()] = sid
        for row in _read_bz2_csv(os.path.join(directory, "staStations.csv.bz2")):
            sid = int(row["stationID"])
            self.stations[sid] = (
                row["stationName"],
                int(row["solarSystemID"]),
                int(row["regionID"]),
            )
            self.station_by_name[row["stationName"]] = sid


# ------------------------------------------------------------------ parsing


def _decompress(body):
    if not body:
        raise ApiError(400, "INVALID_FORMAT", "Empty request body; expected gzipped CSV")
    try:
        return gzip.decompress(body).decode("utf-8-sig")
    except (OSError, EOFError, zlib.error) as e:
        raise ApiError(400, "INVALID_FORMAT", f"Could not decompress gzip body: {e}")
    except UnicodeDecodeError as e:
        raise ApiError(400, "INVALID_FORMAT", f"CSV is not valid UTF-8: {e}")


def _read_csv(text, expected):
    try:
        reader = csv.reader(io.StringIO(text))
        header = next(reader, None)
        if header is None:
            raise ApiError(400, "INVALID_FORMAT", "CSV is empty; missing header row")
        header = [h.strip() for h in header]
        if sorted(header) != sorted(expected) or len(set(header)) != len(header):
            missing = [c for c in expected if c not in header]
            extra = [c for c in header if c not in expected]
            raise ApiError(
                400,
                "INVALID_FORMAT",
                f"CSV columns must be exactly {expected}; "
                f"missing={missing}, unexpected={extra}",
            )
        rows = []
        for lineno, raw in enumerate(reader, start=2):
            if not raw or all(not c.strip() for c in raw):
                continue
            if len(raw) != len(header):
                raise ApiError(
                    400,
                    "INVALID_FORMAT",
                    f"Line {lineno}: expected {len(header)} fields, got {len(raw)}",
                )
            rows.append((lineno, dict(zip(header, raw))))
        return rows
    except csv.Error as e:
        raise ApiError(400, "INVALID_FORMAT", f"CSV parse error: {e}")


def _parse_bool(value):
    v = value.strip().lower()
    if v in ("true", "1", "t", "yes", "y"):
        return True
    if v in ("false", "0", "f", "no", "n"):
        return False
    raise ValueError(f"invalid boolean {value!r}")


def _parse_int(value):
    v = value.strip()
    try:
        return int(v)
    except ValueError:
        f = float(v)
        if not f.is_integer():
            raise
        return int(f)


def _parse_issued(value):
    v = value.strip()
    if v.endswith("Z") or v.endswith("z"):
        v = v[:-1] + "+00:00"
    dt = datetime.fromisoformat(v)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def parse_order(lineno, row):
    try:
        return {
            "order_id": _parse_int(row["order_id"]),
            "duration": _parse_int(row["duration"]),
            "is_buy_order": _parse_bool(row["is_buy_order"]),
            "issued": _parse_issued(row["issued"]),
            "location_id": _parse_int(row["location_id"]),
            "min_volume": _parse_int(row["min_volume"]),
            "price": float(row["price"]),
            "range": row["range"],
            "system_id": _parse_int(row["system_id"]),
            "type_id": _parse_int(row["type_id"]),
            "volume_remain": _parse_int(row["volume_remain"]),
            "volume_total": _parse_int(row["volume_total"]),
        }
    except (ValueError, TypeError) as e:
        raise ApiError(400, "INVALID_FORMAT", f"Line {lineno}: invalid value: {e}")


# ----------------------------------------------------------------- analytics


def thresholds(orders):
    """Return (buy_threshold, sell_threshold) for the given orders of one type."""
    buys = [o["price"] for o in orders if o["is_buy_order"]]
    sells = [o["price"] for o in orders if not o["is_buy_order"]]
    bt = max(buys) * BUY_OUTLIER_FACTOR if buys else None
    st = min(sells) * SELL_OUTLIER_FACTOR if sells else None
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


def pct_price(orders, best_first_desc, pct=0.05):
    """Volume weighted average price of the top `pct` of volume."""
    if not orders:
        return None
    ordered = sorted(orders, key=lambda o: o["price"], reverse=best_first_desc)
    total = sum(o["volume_remain"] for o in ordered)
    if total <= 0:
        return ordered[0]["price"]
    target = total * pct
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
    return value / acc if acc > 0 else ordered[0]["price"]


def type_stats(orders):
    """Full stats for orders of a single type at one location set."""
    bt, st = thresholds(orders)
    filt = apply_filter(orders, bt, st)
    buys = [o for o in filt if o["is_buy_order"]]
    sells = [o for o in filt if not o["is_buy_order"]]
    buy = max((o["price"] for o in buys), default=None)
    sell = min((o["price"] for o in sells), default=None)
    sell_5 = pct_price(sells, best_first_desc=False)
    buy_5 = pct_price(buys, best_first_desc=True)
    sell_volume = sum(o["volume_remain"] for o in sells)
    buy_volume = sum(o["volume_remain"] for o in buys)
    return {
        "buy": buy,
        "sell": sell,
        "buy_5pct": buy_5,
        "sell_5pct": sell_5,
        "buy_orders": len(buys),
        "sell_orders": len(sells),
        "buy_threshold": bt,
        "sell_threshold": st,
        "buy_volume": buy_volume,
        "sell_volume": sell_volume,
        "total_value": (sell_5 * sell_volume) if sell_5 is not None else 0.0,
    }


def _r2(x):
    return None if x is None else round(x, 2)


def _billions(x):
    return round(x / 1e9, 2)


# ------------------------------------------------------------------- state


class State:
    def __init__(self, sde):
        self.sde = sde
        self.lock = threading.RLock()
        self.books = {}  # market -> {order_id: order}
        self.custom_stations = {}  # location_id -> {"type", "name", "system_id"}

    # ---- ingestion
    def ingest_prices(self, body, market, mode, location_id):
        text = _decompress(body)
        rows = _read_csv(text, PRICE_COLUMNS)
        orders = [parse_order(ln, r) for ln, r in rows]
        if location_id is not None:
            orders = [o for o in orders if o["location_id"] == location_id]
        with self.lock:
            if mode == "replace":
                book = {}
                for o in orders:
                    prev = book.get(o["order_id"])
                    if prev is None or o["issued"] >= prev["issued"]:
                        book[o["order_id"]] = o
                self.books[market] = book
            else:
                book = self.books.setdefault(market, {})
                for o in orders:
                    prev = book.get(o["order_id"])
                    if prev is None or o["issued"] >= prev["issued"]:
                        book[o["order_id"]] = o
        return len(orders)

    def ingest_stations(self, body):
        text = _decompress(body)
        rows = _read_csv(text, STATION_COLUMNS)
        parsed = {}
        for ln, r in rows:
            try:
                lid = _parse_int(r["location_id"])
            except ValueError as e:
                raise ApiError(400, "INVALID_FORMAT", f"Line {ln}: invalid location_id: {e}")
            stype = r["type"].strip()
            if stype.lower() not in ("structure", "station"):
                raise ApiError(
                    400,
                    "INVALID_FORMAT",
                    f"Line {ln}: type must be 'Structure' or 'Station', got {stype!r}",
                )
            name = r["name"].strip()
            parsed[lid] = {
                "type": stype.capitalize(),
                "name": name,
                "system_id": self._system_from_name(lid, name),
            }
        with self.lock:
            self.custom_stations.update(parsed)
        return len(rows)

    def _system_from_name(self, lid, name):
        if lid in self.sde.stations:
            return self.sde.stations[lid][1]
        prefix = name.split(" - ", 1)[0].strip()
        sid = self.sde.system_by_name.get(prefix.lower())
        if sid is None:
            # Station-style names e.g. "Jita IV - Moon 4 ..." -> first word(s)
            parts = prefix.split()
            for n in range(len(parts), 0, -1):
                sid = self.sde.system_by_name.get(" ".join(parts[:n]).lower())
                if sid is not None:
                    break
        return sid

    # ---- lookups
    def station_name(self, lid):
        c = self.custom_stations.get(lid)
        if c:
            return c["name"]
        s = self.sde.stations.get(lid)
        if s:
            return s[0]
        return str(lid)

    def order_region(self, o):
        sysinfo = self.sde.systems.get(o["system_id"])
        if sysinfo:
            return sysinfo[1]
        st = self.sde.stations.get(o["location_id"])
        if st:
            return st[2]
        c = self.custom_stations.get(o["location_id"])
        if c and c["system_id"] in self.sde.systems:
            return self.sde.systems[c["system_id"]][1]
        return None

    def all_orders(self):
        merged = {}
        for book in self.books.values():
            for oid, o in book.items():
                prev = merged.get(oid)
                if prev is None or o["issued"] > prev["issued"]:
                    merged[oid] = o
        return merged.values()

    def region_orders(self, region_id):
        return [o for o in self.all_orders() if self.order_region(o) == region_id]

    def resolve_region(self, raw):
        try:
            rid = int(raw)
        except ValueError:
            rid = self.sde.region_by_name.get(raw.strip().lower())
        if rid is None or rid not in self.sde.regions:
            raise ApiError(404, "UNKNOWN_ITEMS", f"Unknown region: {raw}")
        return rid

    def resolve_type(self, raw):
        raw = raw.strip()
        try:
            tid = int(raw)
        except ValueError:
            tid = self.sde.type_by_name.get(raw.lower())
        if tid is None or tid not in self.sde.types:
            return None
        return tid

    # ---- analytics
    @staticmethod
    def _regional_hub(orders):
        counts = {}
        totals = {}
        for o in orders:
            lid = o["location_id"]
            totals[lid] = totals.get(lid, 0) + 1
            if not o["is_buy_order"]:
                counts[lid] = counts.get(lid, 0) + 1
        if not totals:
            return None
        return max(
            totals, key=lambda lid: (counts.get(lid, 0), totals[lid], -lid)
        )

    def region_view(self, region_id, type_ids=None, hubs=None):
        with self.lock:
            orders = self.region_orders(region_id)
            stations_snapshot = dict(self.custom_stations)
        hub = self._regional_hub(orders)

        by_type = {}
        for o in orders:
            by_type.setdefault(o["type_id"], []).append(o)

        filtered = []
        for tid, tos in by_type.items():
            hub_tos = [o for o in tos if o["location_id"] == hub]
            bt, st = thresholds(hub_tos if hub_tos else tos)
            # Fill a missing side from region-wide data
            if bt is None or st is None:
                rbt, rst = thresholds(tos)
                bt = rbt if bt is None else bt
                st = rst if st is None else st
            filtered.extend(apply_filter(tos, bt, st))

        sells = [o for o in filtered if not o["is_buy_order"]]
        buys = [o for o in filtered if o["is_buy_order"]]
        result = {
            "name": self.sde.regions[region_id],
            "sell_orders": len(sells),
            "buy_orders": len(buys),
            "sell_value": _billions(sum(o["price"] * o["volume_remain"] for o in sells)),
            "buy_value": _billions(sum(o["price"] * o["volume_remain"] for o in buys)),
            "unique_items": len({o["type_id"] for o in filtered}),
        }

        if type_ids is not None:
            types = {}
            for tid in type_ids:
                hub_tos = [o for o in by_type.get(tid, []) if o["location_id"] == hub]
                s = type_stats(hub_tos)
                split = (
                    (s["buy"] + s["sell"]) / 2
                    if s["buy"] is not None and s["sell"] is not None
                    else None
                )
                types[self.sde.types[tid]] = {
                    "buy": s["buy"],
                    "sell": s["sell"],
                    "split": split,
                    "buy_orders": s["buy_orders"],
                    "sell_orders": s["sell_orders"],
                }
            result["types"] = types

        if hubs is not None:
            per_loc = {}
            for o in sells:
                ent = per_loc.setdefault(o["location_id"], [0, 0.0])
                ent[0] += 1
                ent[1] += o["price"] * o["volume_remain"]
            ranked = sorted(per_loc.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))
            out = []
            for lid, (cnt, val) in ranked[:hubs]:
                c = stations_snapshot.get(lid)
                name = c["name"] if c else self.station_name(lid)
                out.append({"station": name, "orders": cnt, "sell_value": _billions(val)})
            result["hubs"] = out
        return result

    def type_detail(self, region_id, type_id):
        with self.lock:
            orders = self.region_orders(region_id)
        hub = self._regional_hub(orders)
        tos = [o for o in orders if o["type_id"] == type_id and o["location_id"] == hub]
        s = type_stats(tos)
        return {
            "name": self.sde.types[type_id],
            "buy": s["buy"],
            "sell": s["sell"],
            "buy_5pct": _r2(s["buy_5pct"]),
            "sell_5pct": _r2(s["sell_5pct"]),
            "buy_orders": s["buy_orders"],
            "sell_orders": s["sell_orders"],
            "buy_threshold": s["buy_threshold"],
            "sell_threshold": s["sell_threshold"],
            "buy_volume": s["buy_volume"],
            "sell_volume": s["sell_volume"],
            "total_value": _r2(s["total_value"]),
        }

    def hub_compare(self, type_id):
        result = {}
        with self.lock:
            books = {k: list(v.values()) for k, v in self.books.items() if k in MAIN_HUBS}
        if not books:
            raise ApiError(404, "NO_PRICE_DATA", "No price data loaded for any main hub")
        for hub in MAIN_HUBS:
            if hub not in books:
                continue
            station_id = self.sde.station_by_name.get(MAIN_HUBS[hub])
            tos = [
                o
                for o in books[hub]
                if o["type_id"] == type_id
                and (station_id is None or o["location_id"] == station_id)
            ]
            s = type_stats(tos)
            has_sell = s["sell"] is not None
            has_buy = s["buy"] is not None
            result[f"{hub}_sell"] = s["sell"]
            result[f"{hub}_buy"] = s["buy"]
            result[f"{hub}_sell_volume"] = s["sell_volume"] if has_sell else None
            result[f"{hub}_buy_volume"] = s["buy_volume"] if has_buy else None
            result[f"{hub}_value"] = (
                _billions(s["sell_5pct"] * s["sell_volume"]) if has_sell else None
            )
            result[f"{hub}_sell_5pct"] = _r2(s["sell_5pct"])
            result[f"{hub}_buy_5pct"] = _r2(s["buy_5pct"])
        return result


# -------------------------------------------------------------------- HTTP


def make_handler(state):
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

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length > 0 else b""

        def _param(self, qs, name, default=None):
            if name in qs and qs[name]:
                return qs[name][0]
            h = self.headers.get(name) or self.headers.get(name.replace("_", "-"))
            return h if h is not None else default

        def _dispatch(self, method):
            try:
                url = urlparse(self.path)
                qs = parse_qs(url.query)
                parts = [p for p in url.path.split("/") if p]
                body = self._body() if method == "POST" else b""
                status, payload = self._route(method, parts, qs, body)
                self._send(status, payload)
            except ApiError as e:
                self._send(e.status, {"error": e.error, "details": e.details})
            except Exception as e:  # pragma: no cover
                self._send(500, {"error": "INTERNAL_ERROR", "details": str(e)})

        def _route(self, method, parts, qs, body):
            if len(parts) < 2 or parts[0] != "v1":
                raise ApiError(404, "NOT_FOUND", f"No route for {self.path}")
            res = parts[1]
            if method == "POST" and res == "prices" and len(parts) == 2:
                market = (self._param(qs, "market", "jita") or "jita").strip().lower()
                mode = (self._param(qs, "mode", "replace") or "replace").strip().lower()
                if mode not in ("replace", "append"):
                    raise ApiError(400, "INVALID_FORMAT", f"Invalid mode {mode!r}")
                loc_raw = self._param(qs, "location_id")
                loc = None
                if loc_raw not in (None, ""):
                    try:
                        loc = int(loc_raw)
                    except ValueError:
                        raise ApiError(400, "INVALID_FORMAT", f"Invalid location_id {loc_raw!r}")
                count = state.ingest_prices(body, market, mode, loc)
                return 200, {"status": "PRICES_UPDATED", "count": count}
            if method == "POST" and res == "stations" and len(parts) == 2:
                count = state.ingest_stations(body)
                return 200, {"status": "STATIONS_UPDATED", "count": count}
            if method == "GET" and res == "market" and len(parts) in (3, 4):
                rid = state.resolve_region(parts[2])
                if len(parts) == 4:
                    tid = state.resolve_type(parts[3])
                    if tid is None:
                        raise ApiError(404, "UNKNOWN_ITEMS", f"Unknown type: {parts[3]}")
                    return 200, state.type_detail(rid, tid)
                type_ids = None
                if "type_ids" in qs:
                    raw = ",".join(qs["type_ids"])
                    items = [x for x in (s.strip() for s in raw.split(",")) if x]
                    type_ids, unknown = [], []
                    for it in items:
                        tid = state.resolve_type(it)
                        if tid is None:
                            unknown.append(it)
                        elif tid not in type_ids:
                            type_ids.append(tid)
                    if unknown:
                        raise ApiError(
                            404, "UNKNOWN_ITEMS", f"Unknown type ids: {', '.join(unknown)}"
                        )
                hubs = None
                if "hubs" in qs:
                    try:
                        hubs = int(qs["hubs"][0])
                    except ValueError:
                        raise ApiError(400, "INVALID_FORMAT", "hubs must be an integer")
                    hubs = max(hubs, 0)
                return 200, state.region_view(rid, type_ids, hubs)
            if method == "GET" and res == "hub-compare" and len(parts) == 3:
                tid = state.resolve_type(parts[2])
                if tid is None:
                    raise ApiError(404, "UNKNOWN_ITEMS", f"Unknown type: {parts[2]}")
                return 200, state.hub_compare(tid)
            raise ApiError(404, "NOT_FOUND", f"No route for {method} {self.path}")

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


def main(argv=None):
    p = argparse.ArgumentParser(description="Market tools API")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--address", default="0.0.0.0")
    p.add_argument("--sde", required=True, help="Directory containing SDE files")
    args = p.parse_args(argv)
    if not os.path.isdir(args.sde):
        print(f"SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    state = State(SDE(args.sde))
    server = ThreadingHTTPServer((args.address, args.port), make_handler(state))
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
