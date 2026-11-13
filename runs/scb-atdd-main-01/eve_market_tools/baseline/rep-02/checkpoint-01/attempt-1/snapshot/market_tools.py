"""Market tooling API: ingest orders, build price books, query market stats."""
import argparse
import csv
import gzip
import io
import math
import os
import threading
import zlib

import pandas as pd
from flask import Flask, jsonify, request

PRICE_COLUMNS = [
    "order_id", "duration", "is_buy_order", "issued", "location_id",
    "min_volume", "price", "range", "system_id", "type_id",
    "volume_remain", "volume_total",
]
INT_COLUMNS = ["order_id", "duration", "location_id", "min_volume",
               "system_id", "type_id", "volume_remain", "volume_total"]
STATION_COLUMNS = ["location_id", "type", "name"]

HUBS = [
    ("jita", 60003760),
    ("amarr", 60008494),
    ("dodixie", 60011866),
    ("rens", 60004588),
    ("hek", 60005686),
]

TRUE_STRS = {"true", "t", "1", "yes", "y"}
FALSE_STRS = {"false", "f", "0", "no", "n"}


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
        types = self._read("invTypes", ["typeID", "typeName"])
        self.type_names = dict(zip(types["typeID"].astype(int), types["typeName"].astype(str)))
        self.type_by_name = {}
        for tid, name in self.type_names.items():
            self.type_by_name.setdefault(name.lower(), tid)
        regions = self._read("mapRegions", ["regionID", "regionName"])
        self.region_names = dict(zip(regions["regionID"].astype(int), regions["regionName"].astype(str)))
        self.region_by_name = {n.lower(): i for i, n in self.region_names.items()}
        systems = self._read("mapSolarSystems", ["regionID", "solarSystemID", "solarSystemName"])
        self.system_region = dict(zip(systems["solarSystemID"].astype(int), systems["regionID"].astype(int)))
        self.system_by_name = {str(n).lower(): int(i) for i, n in
                               zip(systems["solarSystemID"], systems["solarSystemName"])}
        stations = self._read("staStations", ["stationID", "solarSystemID", "regionID", "stationName"])
        self.station_names = dict(zip(stations["stationID"].astype(int), stations["stationName"].astype(str)))
        self.station_system = dict(zip(stations["stationID"].astype(int), stations["solarSystemID"].astype(int)))

    def _read(self, name, cols):
        for ext in (".csv.bz2", ".csv", ".csv.gz"):
            p = os.path.join(self.path, name + ext)
            if os.path.exists(p):
                return pd.read_csv(p, usecols=cols, keep_default_na=False)
        raise FileNotFoundError("SDE file %s not found in %s" % (name, self.path))

    def resolve_type(self, token):
        token = str(token).strip()
        try:
            tid = int(token)
            if tid in self.type_names:
                return tid
        except ValueError:
            tid = self.type_by_name.get(token.lower())
            if tid is not None:
                return tid
        return None

    def resolve_region(self, token):
        token = str(token).strip()
        try:
            rid = int(token)
            return rid if rid in self.region_names else None
        except ValueError:
            return self.region_by_name.get(token.lower())


# --------------------------------------------------------------------------
# Parsing helpers
# --------------------------------------------------------------------------
def decompress(raw):
    if not raw:
        raise ApiError(400, "INVALID_FORMAT", "Request body is empty")
    try:
        data = gzip.decompress(raw)
    except (OSError, EOFError, zlib.error) as exc:
        raise ApiError(400, "INVALID_FORMAT", "Failed to decompress gzip body: %s" % exc)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ApiError(400, "INVALID_FORMAT", "Body is not valid UTF-8 text: %s" % exc)


def read_csv_text(text, expected):
    try:
        reader = csv.reader(io.StringIO(text))
        header = next(reader, None)
    except csv.Error as exc:
        raise ApiError(400, "INVALID_FORMAT", "CSV parse error: %s" % exc)
    if header is None:
        raise ApiError(400, "INVALID_FORMAT", "CSV is empty; no header row found")
    header = [h.strip() for h in header]
    if sorted(header) != sorted(expected) or len(set(header)) != len(header):
        missing = [c for c in expected if c not in header]
        extra = [c for c in header if c not in expected]
        raise ApiError(400, "INVALID_FORMAT",
                       "CSV columns do not match schema. Expected %s; missing=%s extra=%s"
                       % (expected, missing, extra))
    try:
        df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False,
                         skipinitialspace=True)
    except Exception as exc:  # pandas ParserError etc.
        raise ApiError(400, "INVALID_FORMAT", "CSV parse error: %s" % exc)
    df.columns = [c.strip() for c in df.columns]
    return df


def parse_int_col(df, col):
    s = df[col].str.strip()
    num = pd.to_numeric(s, errors="coerce")
    bad = num.isna() | (num != num.round())
    if bad.any():
        idx = bad.idxmax()
        raise ApiError(400, "INVALID_FORMAT",
                       "Column '%s' has non-integer value %r at row %d" % (col, df[col].iloc[idx], idx + 2))
    return num.astype("int64")


def parse_prices(raw):
    text = decompress(raw)
    df = read_csv_text(text, PRICE_COLUMNS)
    out = pd.DataFrame(index=df.index)
    for c in INT_COLUMNS:
        out[c] = parse_int_col(df, c)
    price = pd.to_numeric(df["price"].str.strip(), errors="coerce")
    if price.isna().any():
        idx = price.isna().idxmax()
        raise ApiError(400, "INVALID_FORMAT",
                       "Column 'price' has non-numeric value %r at row %d" % (df["price"].iloc[idx], idx + 2))
    out["price"] = price.astype(float)
    b = df["is_buy_order"].str.strip().str.lower()
    valid = b.isin(TRUE_STRS | FALSE_STRS)
    if not valid.all():
        idx = (~valid).idxmax()
        raise ApiError(400, "INVALID_FORMAT",
                       "Column 'is_buy_order' has non-boolean value %r at row %d"
                       % (df["is_buy_order"].iloc[idx], idx + 2))
    out["is_buy_order"] = b.isin(TRUE_STRS)
    issued = pd.to_datetime(df["issued"].str.strip(), utc=True, errors="coerce")
    if issued.isna().any():
        idx = issued.isna().idxmax()
        raise ApiError(400, "INVALID_FORMAT",
                       "Column 'issued' has invalid ISO-8601 value %r at row %d" % (df["issued"].iloc[idx], idx + 2))
    out["issued"] = issued
    out["range"] = df["range"].astype(str)
    return out[PRICE_COLUMNS].reset_index(drop=True)


def parse_stations(raw):
    text = decompress(raw)
    df = read_csv_text(text, STATION_COLUMNS)
    loc = parse_int_col(df, "location_id")
    types = df["type"].str.strip()
    valid = types.str.lower().isin({"structure", "station"})
    if not valid.all():
        idx = (~valid).idxmax()
        raise ApiError(400, "INVALID_FORMAT",
                       "Column 'type' must be Structure or Station, got %r at row %d" % (df["type"].iloc[idx], idx + 2))
    return list(zip(loc.tolist(), types.tolist(), df["name"].astype(str).tolist()))


def dedupe_newest(df):
    if df.empty:
        return df
    df = df.sort_values("issued", kind="mergesort")
    return df.drop_duplicates("order_id", keep="last").reset_index(drop=True)


# --------------------------------------------------------------------------
# Stats helpers
# --------------------------------------------------------------------------
def filter_outliers(df):
    """Remove outlier orders per type: buys below 10% of the max buy, sells above 10x min sell."""
    if df.empty:
        return df
    buys = df[df["is_buy_order"]]
    sells = df[~df["is_buy_order"]]
    if not buys.empty:
        mx = buys.groupby("type_id")["price"].transform("max")
        buys = buys[buys["price"] >= 0.1 * mx]
    if not sells.empty:
        mn = sells.groupby("type_id")["price"].transform("min")
        sells = sells[sells["price"] <= 10.0 * mn]
    return pd.concat([buys, sells])


def pct5_price(orders, is_buy):
    """Volume weighted average price of the best 5% of volume."""
    if orders.empty:
        return None
    o = orders.sort_values("price", ascending=not is_buy, kind="mergesort")
    prices = o["price"].tolist()
    vols = o["volume_remain"].tolist()
    total = float(sum(vols))
    if total <= 0:
        return float(prices[0])
    target = total * 0.05
    acc = 0.0
    value = 0.0
    for p, v in zip(prices, vols):
        if v <= 0:
            continue
        take = min(float(v), target - acc)
        value += take * p
        acc += take
        if acc >= target - 1e-12:
            break
    return value / acc if acc > 0 else float(prices[0])


def rnd(x, n=2):
    if x is None:
        return None
    try:
        if math.isnan(x):
            return None
    except TypeError:
        return x
    return round(float(x), n)


def side_stats(orders):
    """Compute stats for orders of a single type (already outlier-filtered or not)."""
    raw_buys = orders[orders["is_buy_order"]]
    raw_sells = orders[~orders["is_buy_order"]]
    buy_max = float(raw_buys["price"].max()) if not raw_buys.empty else None
    sell_min = float(raw_sells["price"].min()) if not raw_sells.empty else None
    buy_thr = buy_max * 0.1 if buy_max is not None else None
    sell_thr = sell_min * 10.0 if sell_min is not None else None
    buys = raw_buys[raw_buys["price"] >= buy_thr] if buy_thr is not None else raw_buys
    sells = raw_sells[raw_sells["price"] <= sell_thr] if sell_thr is not None else raw_sells
    return {
        "buy": buy_max,
        "sell": sell_min,
        "buy_5pct": pct5_price(buys, True),
        "sell_5pct": pct5_price(sells, False),
        "buy_orders": int(len(buys)),
        "sell_orders": int(len(sells)),
        "buy_threshold": buy_thr,
        "sell_threshold": sell_thr,
        "buy_volume": int(buys["volume_remain"].sum()),
        "sell_volume": int(sells["volume_remain"].sum()),
    }


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
class State:
    def __init__(self, sde):
        self.sde = sde
        self.lock = threading.RLock()
        self.books = {}
        self.stations = {}  # location_id -> (type, name)
        self._combined = None

    def ingest_prices(self, market, mode, df):
        with self.lock:
            if mode == "append" and market in self.books:
                df = dedupe_newest(pd.concat([self.books[market], df], ignore_index=True))
            else:
                df = dedupe_newest(df)
            self.books[market] = df
            self._combined = None

    def combined(self):
        with self.lock:
            if self._combined is None:
                frames = [b for b in self.books.values() if not b.empty]
                if not frames:
                    self._combined = pd.DataFrame({c: pd.Series(dtype=t) for c, t in [
                        ("order_id", "int64"), ("duration", "int64"), ("is_buy_order", "bool"),
                        ("issued", "datetime64[ns, UTC]"), ("location_id", "int64"),
                        ("min_volume", "int64"), ("price", "float64"), ("range", "object"),
                        ("system_id", "int64"), ("type_id", "int64"),
                        ("volume_remain", "int64"), ("volume_total", "int64")]})
                elif len(frames) == 1:
                    self._combined = frames[0]
                else:
                    self._combined = dedupe_newest(pd.concat(frames, ignore_index=True))
                if not self._combined.empty:
                    regions = self._combined["system_id"].map(self.sde.system_region)
                    self._combined = self._combined.assign(region_id=regions.fillna(-1).astype("int64"))
                else:
                    self._combined = self._combined.assign(region_id=pd.Series(dtype="int64"))
            return self._combined

    def station_name(self, loc):
        loc = int(loc)
        if loc in self.sde.station_names:
            return self.sde.station_names[loc]
        if loc in self.stations:
            return self.stations[loc][1]
        return str(loc)


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------
def create_app(sde_path):
    sde = SDE(sde_path)
    state = State(sde)
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = None

    @app.errorhandler(ApiError)
    def handle_api_error(exc):
        return jsonify({"error": exc.error, "details": exc.details}), exc.status

    @app.errorhandler(404)
    def handle_404(exc):
        return jsonify({"error": "NOT_FOUND", "details": "Route not found"}), 404

    @app.errorhandler(405)
    def handle_405(exc):
        return jsonify({"error": "METHOD_NOT_ALLOWED", "details": "Method not allowed"}), 405

    def opt(name, default=None):
        v = request.args.get(name)
        if v is None:
            for h in (name, "X-" + name, name.replace("_", "-"), "X-" + name.replace("_", "-")):
                v = request.headers.get(h)
                if v is not None:
                    break
        if v is None or str(v).strip() == "":
            return default
        return str(v).strip()

    def unknown(details):
        raise ApiError(404, "UNKNOWN_ITEMS", details)

    def get_region(token):
        rid = sde.resolve_region(token)
        if rid is None:
            unknown("Unknown region: %s" % token)
        return rid

    def get_type(token):
        tid = sde.resolve_type(token)
        if tid is None:
            unknown("Unknown type: %s" % token)
        return tid

    @app.route("/v1/prices", methods=["POST"])
    def post_prices():
        market = (opt("market", "jita") or "jita").lower()
        mode = (opt("mode", "replace") or "replace").lower()
        if mode not in ("replace", "append"):
            raise ApiError(400, "INVALID_FORMAT", "mode must be 'replace' or 'append', got %r" % mode)
        loc = opt("location_id")
        df = parse_prices(request.get_data())
        if loc is not None:
            try:
                loc_id = int(loc)
            except ValueError:
                raise ApiError(400, "INVALID_FORMAT", "location_id must be an integer, got %r" % loc)
            df = df[df["location_id"] == loc_id].reset_index(drop=True)
        state.ingest_prices(market, mode, df)
        return jsonify({"status": "PRICES_UPDATED", "count": int(len(df))})

    @app.route("/v1/stations", methods=["POST"])
    def post_stations():
        rows = parse_stations(request.get_data())
        with state.lock:
            for loc, typ, name in rows:
                state.stations[loc] = (typ, name)
        return jsonify({"status": "STATIONS_UPDATED", "count": len(rows)})

    @app.route("/v1/market/<region>", methods=["GET"])
    def market_region(region):
        rid = get_region(region)
        type_tokens = []
        raw_types = request.args.getlist("type_ids")
        for chunk in raw_types:
            type_tokens.extend(t.strip() for t in chunk.split(",") if t.strip())
        type_ids = []
        bad = []
        for t in type_tokens:
            tid = sde.resolve_type(t)
            if tid is None:
                bad.append(t)
            else:
                type_ids.append(tid)
        if bad:
            unknown("Unknown type ids: %s" % ", ".join(bad))
        hubs_n = request.args.get("hubs")
        if hubs_n is not None:
            try:
                hubs_n = int(hubs_n)
            except ValueError:
                raise ApiError(400, "INVALID_FORMAT", "hubs must be an integer")

        orders = state.combined()
        reg = orders[orders["region_id"] == rid]
        filt = filter_outliers(reg)
        buys = filt[filt["is_buy_order"]]
        sells = filt[~filt["is_buy_order"]]
        result = {
            "name": sde.region_names[rid],
            "sell_orders": int(len(sells)),
            "buy_orders": int(len(buys)),
            "sell_value": rnd(float((sells["price"] * sells["volume_remain"]).sum()) / 1e9),
            "buy_value": rnd(float((buys["price"] * buys["volume_remain"]).sum()) / 1e9),
            "unique_items": int(filt["type_id"].nunique()),
        }
        loc_stats = None
        if not sells.empty:
            g = sells.assign(value=sells["price"] * sells["volume_remain"]).groupby("location_id")
            loc_stats = pd.DataFrame({"orders": g.size(), "value": g["value"].sum()}).reset_index()
            loc_stats = loc_stats.sort_values(["orders", "location_id"], ascending=[False, True])
        hub_loc = int(loc_stats["location_id"].iloc[0]) if loc_stats is not None else None

        if type_ids:
            types_out = {}
            hub_orders = filt[filt["location_id"] == hub_loc] if hub_loc is not None else filt.iloc[0:0]
            for tid in type_ids:
                tb = buys[buys["type_id"] == tid]
                ts = sells[sells["type_id"] == tid]
                hb = hub_orders[(hub_orders["type_id"] == tid) & hub_orders["is_buy_order"]]
                hs = hub_orders[(hub_orders["type_id"] == tid) & ~hub_orders["is_buy_order"]]
                b = float(hb["price"].max()) if not hb.empty else None
                s = float(hs["price"].min()) if not hs.empty else None
                split = (b + s) / 2.0 if b is not None and s is not None else None
                types_out[sde.type_names[tid]] = {
                    "buy": rnd(b),
                    "sell": rnd(s),
                    "split": rnd(split),
                    "buy_orders": int(len(tb)),
                    "sell_orders": int(len(ts)),
                }
            result["types"] = types_out
        if hubs_n is not None:
            hubs_out = []
            if loc_stats is not None and hubs_n > 0:
                for _, row in loc_stats.head(hubs_n).iterrows():
                    hubs_out.append({
                        "station": state.station_name(row["location_id"]),
                        "orders": int(row["orders"]),
                        "sell_value": rnd(float(row["value"]) / 1e9),
                    })
            result["hubs"] = hubs_out
        return jsonify(result)

    @app.route("/v1/market/<region>/<type_token>", methods=["GET"])
    def market_region_type(region, type_token):
        rid = get_region(region)
        tid = get_type(type_token)
        orders = state.combined()
        sub = orders[(orders["region_id"] == rid) & (orders["type_id"] == tid)]
        st = side_stats(sub)
        total_value = st["sell_5pct"] * st["sell_volume"] if st["sell_5pct"] is not None else None
        return jsonify({
            "name": sde.type_names[tid],
            "buy": rnd(st["buy"]),
            "sell": rnd(st["sell"]),
            "buy_5pct": rnd(st["buy_5pct"]),
            "sell_5pct": rnd(st["sell_5pct"]),
            "buy_orders": st["buy_orders"],
            "sell_orders": st["sell_orders"],
            "buy_threshold": rnd(st["buy_threshold"]),
            "sell_threshold": rnd(st["sell_threshold"]),
            "buy_volume": st["buy_volume"],
            "sell_volume": st["sell_volume"],
            "total_value": rnd(total_value),
        })

    @app.route("/v1/hub-compare/<type_token>", methods=["GET"])
    def hub_compare(type_token):
        tid = get_type(type_token)
        orders = state.combined()
        result = {}
        any_hub = False
        for hub, loc in HUBS:
            at_hub = orders[orders["location_id"] == loc]
            if at_hub.empty:
                continue
            any_hub = True
            sub = at_hub[at_hub["type_id"] == tid]
            st = side_stats(sub)
            has_sell = st["sell_orders"] > 0
            has_buy = st["buy_orders"] > 0
            value = (st["sell_5pct"] * st["sell_volume"] / 1e9) if st["sell_5pct"] is not None else None
            result["%s_sell" % hub] = rnd(st["sell"])
            result["%s_buy" % hub] = rnd(st["buy"])
            result["%s_sell_volume" % hub] = st["sell_volume"] if has_sell else None
            result["%s_buy_volume" % hub] = st["buy_volume"] if has_buy else None
            result["%s_value" % hub] = rnd(value)
            result["%s_sell_5pct" % hub] = rnd(st["sell_5pct"])
            result["%s_buy_5pct" % hub] = rnd(st["buy_5pct"])
        if not any_hub:
            raise ApiError(404, "NO_PRICE_DATA", "No price data available for any main hub")
        return jsonify(result)

    return app


def main():
    parser = argparse.ArgumentParser(description="Market tools API server")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--address", default="127.0.0.1")
    parser.add_argument("--sde", required=True, help="Path to SDE directory")
    args = parser.parse_args()
    app = create_app(args.sde)
    app.run(host=args.address, port=args.port, threaded=True)


if __name__ == "__main__":
    main()
