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


# --------------------------------------------------------------------------- SDE
def _read_bz2_csv(path):
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


class SDE:
    def __init__(self, directory):
        self.types = {}  # type_id -> name
        self.regions = {}  # region_id -> name
        self.system_region = {}  # system_id -> region_id
        self.system_by_name = {}  # lower name -> system_id
        self.stations = {}  # station_id -> (name, system_id)
        for row in _read_bz2_csv(os.path.join(directory, "invTypes.csv.bz2")):
            self.types[int(row["typeID"])] = row["typeName"]
        for row in _read_bz2_csv(os.path.join(directory, "mapRegions.csv.bz2")):
            self.regions[int(row["regionID"])] = row["regionName"]
        for row in _read_bz2_csv(os.path.join(directory, "mapSolarSystems.csv.bz2")):
            sid = int(row["solarSystemID"])
            self.system_region[sid] = int(row["regionID"])
            self.system_by_name[row["solarSystemName"].lower()] = sid
        for row in _read_bz2_csv(os.path.join(directory, "staStations.csv.bz2")):
            self.stations[int(row["stationID"])] = (
                row["stationName"],
                int(row["solarSystemID"]),
            )
        self.station_by_name = {name: sid for sid, (name, _) in self.stations.items()}


# --------------------------------------------------------------------------- parsing
def _parse_bool(value):
    v = value.strip().lower()
    if v in ("true", "1", "t", "yes", "y"):
        return True
    if v in ("false", "0", "f", "no", "n"):
        return False
    raise ValueError(f"invalid boolean {value!r}")


def _parse_datetime(value):
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


_CONVERTERS = {
    "int": lambda v: int(float(v)) if "." in v or "e" in v.lower() else int(v),
    "float": float,
    "bool": _parse_bool,
    "datetime": _parse_datetime,
    "str": lambda v: v,
}


def parse_gz_csv(body, schema):
    if not body:
        raise ApiError(400, "INVALID_FORMAT", "Request body is empty")
    try:
        raw = gzip.decompress(body)
    except (OSError, EOFError, zlib.error) as exc:
        raise ApiError(400, "INVALID_FORMAT", f"Failed to decompress gzip body: {exc}")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ApiError(400, "INVALID_FORMAT", f"Body is not valid UTF-8: {exc}")
    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        header = next(reader, None)
        if header is None:
            raise ApiError(400, "INVALID_FORMAT", "CSV is empty (no header row)")
        header = [h.strip() for h in header]
        expected = set(schema)
        got = set(header)
        if got != expected or len(header) != len(expected):
            missing = sorted(expected - got)
            extra = sorted(got - expected)
            parts = []
            if missing:
                parts.append(f"missing columns: {', '.join(missing)}")
            if extra:
                parts.append(f"unexpected columns: {', '.join(extra)}")
            if not parts:
                parts.append("duplicate columns")
            raise ApiError(
                400,
                "INVALID_FORMAT",
                "CSV columns do not match schema (" + "; ".join(parts) + ")",
            )
        rows = []
        for lineno, rec in enumerate(reader, start=2):
            if not rec or all(not c.strip() for c in rec):
                continue
            if len(rec) != len(header):
                raise ApiError(
                    400,
                    "INVALID_FORMAT",
                    f"Line {lineno}: expected {len(header)} fields, got {len(rec)}",
                )
            out = {}
            for col, val in zip(header, rec):
                try:
                    out[col] = _CONVERTERS[schema[col]](val)
                except (ValueError, TypeError) as exc:
                    raise ApiError(
                        400,
                        "INVALID_FORMAT",
                        f"Line {lineno}: invalid value {val!r} for column "
                        f"{col} ({schema[col]}): {exc}",
                    )
            rows.append(out)
        return rows
    except csv.Error as exc:
        raise ApiError(400, "INVALID_FORMAT", f"CSV parse error: {exc}")


# --------------------------------------------------------------------------- stats
def thresholds(orders):
    """Return (buy_threshold, sell_threshold) from raw orders (None if absent)."""
    buys = [o["price"] for o in orders if o["is_buy_order"]]
    sells = [o["price"] for o in orders if not o["is_buy_order"]]
    buy_t = max(buys) * 0.1 if buys else None
    sell_t = min(sells) * 10 if sells else None
    return buy_t, sell_t


def filter_outliers(orders, buy_t=None, sell_t=None, compute=True):
    if compute:
        buy_t, sell_t = thresholds(orders)
    buys = [
        o for o in orders if o["is_buy_order"] and (buy_t is None or o["price"] >= buy_t)
    ]
    sells = [
        o
        for o in orders
        if not o["is_buy_order"] and (sell_t is None or o["price"] <= sell_t)
    ]
    return buys, sells, buy_t, sell_t


def pct5(orders, is_buy):
    if not orders:
        return None
    ordered = sorted(orders, key=lambda o: o["price"], reverse=is_buy)
    total = sum(o["volume_remain"] for o in ordered)
    if total <= 0:
        return ordered[0]["price"]
    target = total * 0.05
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
    return value / acc if acc else ordered[0]["price"]


def type_stats(orders):
    """Full stats for orders of a single type at a single location set."""
    buys, sells, buy_t, sell_t = filter_outliers(orders)
    best_buy = max((o["price"] for o in buys), default=None)
    best_sell = min((o["price"] for o in sells), default=None)
    sell_volume = sum(o["volume_remain"] for o in sells)
    buy_volume = sum(o["volume_remain"] for o in buys)
    sell5 = pct5(sells, False)
    buy5 = pct5(buys, True)
    return {
        "buy": best_buy,
        "sell": best_sell,
        "buy_5pct": buy5,
        "sell_5pct": sell5,
        "buy_orders": len(buys),
        "sell_orders": len(sells),
        "buy_threshold": buy_t,
        "sell_threshold": sell_t,
        "buy_volume": buy_volume,
        "sell_volume": sell_volume,
        "total_value": sell5 * sell_volume if sell5 is not None else None,
    }


def r2(x):
    return None if x is None else round(x, 2)


def billions(x):
    return round(x / 1e9, 2)


def group_by(orders, key):
    out = {}
    for o in orders:
        out.setdefault(o[key], []).append(o)
    return out


# --------------------------------------------------------------------------- app
class App:
    def __init__(self, sde):
        self.sde = sde
        self.lock = threading.RLock()
        self.books = {}  # market -> {order_id: order}
        self.custom_stations = {}  # location_id -> (name, type)
        self.hub_ids = {}
        for key, name in HUBS:
            sid = sde.station_by_name.get(name)
            if sid is not None:
                self.hub_ids[key] = sid

    # ---- helpers
    def all_orders(self):
        merged = {}
        for book in self.books.values():
            for oid, o in book.items():
                cur = merged.get(oid)
                if cur is None or o["issued"] >= cur["issued"]:
                    merged[oid] = o
        return list(merged.values())

    def station_name(self, location_id):
        if location_id in self.custom_stations:
            return self.custom_stations[location_id][0]
        if location_id in self.sde.stations:
            return self.sde.stations[location_id][0]
        return str(location_id)

    def type_name(self, type_id):
        name = self.sde.types.get(type_id)
        if name is None:
            raise ApiError(404, "UNKNOWN_ITEMS", f"Unknown type id: {type_id}")
        return name

    def region_name(self, region_id):
        name = self.sde.regions.get(region_id)
        if name is None:
            raise ApiError(404, "UNKNOWN_ITEMS", f"Unknown region id: {region_id}")
        return name

    def region_orders(self, region_id):
        sr = self.sde.system_region
        return [o for o in self.all_orders() if sr.get(o["system_id"]) == region_id]

    @staticmethod
    def regional_hub(orders):
        counts = {}
        for o in orders:
            if not o["is_buy_order"]:
                counts[o["location_id"]] = counts.get(o["location_id"], 0) + 1
        if not counts:
            return None
        return max(counts.items(), key=lambda kv: (kv[1], -kv[0]))[0]

    # ---- endpoints
    def post_prices(self, body, params):
        market = (params.get("market") or "jita").strip().lower() or "jita"
        mode = (params.get("mode") or "replace").strip().lower()
        if mode not in ("replace", "append"):
            raise ApiError(
                400, "INVALID_FORMAT", f"Invalid mode {mode!r}; use replace or append"
            )
        loc = params.get("location_id")
        loc_filter = None
        if loc not in (None, ""):
            try:
                loc_filter = int(loc)
            except ValueError:
                raise ApiError(400, "INVALID_FORMAT", f"Invalid location_id {loc!r}")
        rows = parse_gz_csv(body, PRICE_SCHEMA)
        if loc_filter is not None:
            rows = [r for r in rows if r["location_id"] == loc_filter]
        with self.lock:
            if mode == "replace":
                book = {}
            else:
                book = dict(self.books.get(market, {}))
            for r in rows:
                cur = book.get(r["order_id"])
                if cur is None or r["issued"] >= cur["issued"]:
                    book[r["order_id"]] = r
            self.books[market] = book
        return 200, {"status": "PRICES_UPDATED", "count": len(rows)}

    def post_stations(self, body, params):
        rows = parse_gz_csv(body, STATION_SCHEMA)
        for r in rows:
            if r["type"].strip().lower() not in ("structure", "station"):
                raise ApiError(
                    400,
                    "INVALID_FORMAT",
                    f"Invalid station type {r['type']!r}; expected Structure or Station",
                )
        with self.lock:
            for r in rows:
                self.custom_stations[r["location_id"]] = (r["name"], r["type"])
        return 200, {"status": "STATIONS_UPDATED", "count": len(rows)}

    def get_region(self, region_id, params):
        name = self.region_name(region_id)
        type_ids = None
        raw_types = params.get("type_ids")
        if raw_types is not None:
            type_ids = []
            bad = []
            for part in raw_types.split(","):
                part = part.strip()
                if not part:
                    continue
                try:
                    tid = int(part)
                except ValueError:
                    bad.append(part)
                    continue
                if tid not in self.sde.types:
                    bad.append(part)
                else:
                    type_ids.append(tid)
            if bad:
                raise ApiError(404, "UNKNOWN_ITEMS", f"Unknown type ids: {', '.join(bad)}")
        hubs_n = None
        if params.get("hubs") not in (None, ""):
            try:
                hubs_n = int(params["hubs"])
            except ValueError:
                raise ApiError(400, "INVALID_FORMAT", "hubs must be an integer")

        with self.lock:
            orders = self.region_orders(region_id)
        hub = self.regional_hub(orders)
        by_type = group_by(orders, "type_id")

        # Outlier thresholds per type from the regional hub (fallback: region).
        kept = []
        for tid, tos in by_type.items():
            hub_tos = [o for o in tos if o["location_id"] == hub]
            hb, hs = thresholds(hub_tos)
            rb, rs = thresholds(tos)
            buy_t = hb if hb is not None else rb
            sell_t = hs if hs is not None else rs
            b, s, _, _ = filter_outliers(tos, buy_t, sell_t, compute=False)
            kept.extend(b)
            kept.extend(s)

        sells = [o for o in kept if not o["is_buy_order"]]
        buys = [o for o in kept if o["is_buy_order"]]
        result = {
            "name": name,
            "sell_orders": len(sells),
            "buy_orders": len(buys),
            "sell_value": billions(sum(o["price"] * o["volume_remain"] for o in sells)),
            "buy_value": billions(sum(o["price"] * o["volume_remain"] for o in buys)),
            "unique_items": len({o["type_id"] for o in kept}),
        }

        if type_ids is not None:
            types = {}
            for tid in type_ids:
                hub_tos = [
                    o for o in by_type.get(tid, []) if o["location_id"] == hub
                ]
                st = type_stats(hub_tos)
                split = (
                    (st["buy"] + st["sell"]) / 2
                    if st["buy"] is not None and st["sell"] is not None
                    else None
                )
                types[self.sde.types[tid]] = {
                    "buy": st["buy"],
                    "sell": st["sell"],
                    "split": r2(split),
                    "buy_orders": st["buy_orders"],
                    "sell_orders": st["sell_orders"],
                }
            result["types"] = types

        if hubs_n is not None:
            by_loc = group_by(sells, "location_id")
            ranked = sorted(by_loc.items(), key=lambda kv: (-len(kv[1]), kv[0]))
            result["hubs"] = [
                {
                    "station": self.station_name(loc),
                    "orders": len(los),
                    "sell_value": billions(
                        sum(o["price"] * o["volume_remain"] for o in los)
                    ),
                }
                for loc, los in ranked[: max(hubs_n, 0)]
            ]
        return 200, result

    def get_region_type(self, region_id, type_id):
        self.region_name(region_id)
        name = self.type_name(type_id)
        with self.lock:
            orders = self.region_orders(region_id)
        hub = self.regional_hub(orders)
        tos = [o for o in orders if o["type_id"] == type_id and o["location_id"] == hub]
        st = type_stats(tos)
        out = {"name": name}
        out.update(st)
        for k in ("buy_5pct", "sell_5pct", "buy_threshold", "sell_threshold", "total_value"):
            out[k] = r2(out[k])
        return 200, out

    def get_hub_compare(self, type_id):
        self.type_name(type_id)
        with self.lock:
            orders = self.all_orders()
            book_names = set(self.books)
        by_loc = group_by(orders, "location_id")
        out = {}
        any_hub = False
        for key, _ in HUBS:
            sid = self.hub_ids.get(key)
            loc_orders = by_loc.get(sid, []) if sid is not None else []
            if not loc_orders and key not in book_names:
                continue
            any_hub = True
            st = type_stats([o for o in loc_orders if o["type_id"] == type_id])
            has_sell = st["sell"] is not None
            has_buy = st["buy"] is not None
            value = (
                billions(st["sell_5pct"] * st["sell_volume"]) if has_sell else None
            )
            out[f"{key}_sell"] = st["sell"]
            out[f"{key}_buy"] = st["buy"]
            out[f"{key}_sell_volume"] = st["sell_volume"] if has_sell else None
            out[f"{key}_buy_volume"] = st["buy_volume"] if has_buy else None
            out[f"{key}_value"] = value
            out[f"{key}_sell_5pct"] = r2(st["sell_5pct"])
            out[f"{key}_buy_5pct"] = r2(st["buy_5pct"])
        if not any_hub:
            raise ApiError(
                404, "NO_PRICE_DATA", "No price data is available for any market hub"
            )
        return 200, out


# --------------------------------------------------------------------------- HTTP
def make_handler(app):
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

        def _params(self, parsed):
            params = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
            # header options as fallback
            for key in ("market", "mode", "location_id"):
                if key not in params:
                    hv = self.headers.get(key) or self.headers.get(f"X-{key}")
                    if hv is not None:
                        params[key] = hv
            return params

        def _dispatch(self, method):
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            params = self._params(parsed)
            body = b""
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                body = self.rfile.read(length)
            try:
                if len(parts) < 2 or parts[0] != "v1":
                    raise ApiError(404, "NOT_FOUND", f"No route for {parsed.path}")
                route = parts[1:]
                if method == "POST" and route == ["prices"]:
                    status, payload = app.post_prices(body, params)
                elif method == "POST" and route == ["stations"]:
                    status, payload = app.post_stations(body, params)
                elif method == "GET" and route[0] == "market" and len(route) in (2, 3):
                    region_id = _int_or_404(route[1], "region")
                    if len(route) == 2:
                        status, payload = app.get_region(region_id, params)
                    else:
                        type_id = _int_or_404(route[2], "type")
                        status, payload = app.get_region_type(region_id, type_id)
                elif method == "GET" and route[0] == "hub-compare" and len(route) == 2:
                    status, payload = app.get_hub_compare(_int_or_404(route[1], "type"))
                else:
                    raise ApiError(404, "NOT_FOUND", f"No route for {parsed.path}")
            except ApiError as exc:
                status, payload = exc.status, {"error": exc.error, "details": exc.details}
            except Exception as exc:  # pragma: no cover
                status, payload = 500, {"error": "INTERNAL_ERROR", "details": str(exc)}
            self._send(status, payload)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


def _int_or_404(value, what):
    try:
        return int(value)
    except ValueError:
        raise ApiError(404, "UNKNOWN_ITEMS", f"Unknown {what} id: {value}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Market tools API")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--address", default="0.0.0.0")
    parser.add_argument("--sde", required=True, help="Path to SDE directory")
    args = parser.parse_args(argv)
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
