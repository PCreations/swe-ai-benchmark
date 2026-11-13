"""Market tooling API: ingest orders, build price books, query market stats."""
import argparse
import csv
import gzip
import io
import math
import os
import threading
import uuid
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


GAS_GROUPS = {711, 4168}  # Harvestable Cloud, Compressed Gas

STRUCTURE_SM = {"npc_station": 0.0, "citadel": 0.0, "athanor": 0.02, "tatara": 0.055}
RIG_RM = {None: 0.0, "t1": 1.0, "t2": 3.0}
SECURITY_SEC = {"highsec": 0.0, "lowsec": 0.06, "nullsec": 0.12}
IMPLANT_IM = {None: 0.0, "RX-801": 0.01, "RX-802": 0.02, "RX-804": 0.04}
DEFAULT_EFFICIENCY = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}
MARKET_HUBS = {"jita": 60003760, "amarr": 60008494, "dodixie": 60011866, "rens": 60004588, "hek": 60005686}


def to_int(v, default):
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return default


def to_float(v, default):
    try:
        f = float(str(v).strip())
        return default if math.isnan(f) else f
    except (TypeError, ValueError):
        return default


def load_ship_volumes(path):
    vols = {}
    if not os.path.exists(path):
        return vols
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if ":" not in line:
                continue
            k, v = line.rsplit(":", 1)
            k = k.strip().strip("'\"")
            f = to_float(v.strip().strip("'\""), None)
            if k and f is not None:
                vols[k] = f
    return vols


class JsonError(Exception):
    def __init__(self, status, body):
        super().__init__(body)
        self.status = status
        self.body = body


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
        self._reprocessing_loaded = False

    def load_reprocessing(self):
        """Lazily load the tables needed for reprocessing."""
        if self._reprocessing_loaded:
            return
        types = self._read("invTypes", ["typeID", "groupID", "typeName", "volume", "portionSize", "published"])
        groups = self._read("invGroups", ["groupID", "categoryID", "groupName"])
        group_cat = dict(zip(groups["groupID"].astype(int), groups["categoryID"].astype(int)))
        group_name = dict(zip(groups["groupID"].astype(int), groups["groupName"].astype(str)))
        ship_vols = load_ship_volumes(os.path.join(self.path, "ship_volumes.yaml"))
        self.type_group = {}
        self.type_category = {}
        self.type_volume = {}
        self.type_portion = {}
        for tid, gid, vol, portion in zip(types["typeID"], types["groupID"], types["volume"], types["portionSize"]):
            tid = int(tid)
            gid = to_int(gid, -1)
            self.type_group[tid] = gid
            cat = group_cat.get(gid, -1)
            self.type_category[tid] = cat
            v = to_float(vol, 0.0)
            if cat == 6 and group_name.get(gid) in ship_vols:
                v = ship_vols[group_name[gid]]
            self.type_volume[tid] = v
            self.type_portion[tid] = max(1, to_int(portion, 1))
        mats = self._read("invTypeMaterials", ["typeID", "materialTypeID", "quantity"])
        self.materials = {}
        for tid, mid, q in zip(mats["typeID"].astype(int), mats["materialTypeID"].astype(int),
                               mats["quantity"].astype(int)):
            self.materials.setdefault(tid, []).append((mid, q))
        # Name lookup for reprocessing: prefer published / reprocessable types on duplicate names.
        self.reprocess_by_name = {}
        best = {}
        for tid, name, pub in zip(types["typeID"].astype(int), types["typeName"].astype(str), types["published"]):
            key = name.strip().lower()
            score = (1 if str(pub).strip() == "1" else 0, 1 if tid in self.materials else 0)
            if key not in best or score > best[key]:
                best[key] = score
                self.reprocess_by_name[key] = tid
        attrs = self._read("dgmTypeAttributes", ["typeID", "attributeID", "valueInt", "valueFloat"])
        attrs = attrs[attrs["attributeID"].astype(int) == 790]
        self.processing_skill = {}
        for tid, vi, vf in zip(attrs["typeID"].astype(int), attrs["valueInt"], attrs["valueFloat"]):
            v = to_int(vi, None)
            if v is None:
                f = to_float(vf, None)
                v = int(f) if f is not None else None
            if v is not None:
                self.processing_skill[tid] = v
        self._reprocessing_loaded = True

    def reprocess_class(self, tid):
        if self.type_category.get(tid) == 25:
            return "ore"
        if self.type_group.get(tid) in GAS_GROUPS:
            return "gas"
        return "scrap"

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
        self.effective_ts = None
        self.volumes = None  # DataFrame of history rows
        self._vol_stats = None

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
    try:
        app.json.sort_keys = False
    except AttributeError:
        app.config["JSON_SORT_KEYS"] = False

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
        if not df.empty:
            with state.lock:
                state.effective_ts = df["issued"].max()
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

    # ------------------------------------------------------------------
    # Reprocessing
    # ------------------------------------------------------------------
    api_keys = {}

    @app.errorhandler(JsonError)
    def handle_json_error(exc):
        return jsonify(exc.body), exc.status

    def invalid_value(path, message):
        raise JsonError(404, {"code": "INVALID_VALUE", "path": path, "message": message})

    def check_enum(value, allowed, path, default):
        if value is None:
            return default
        if not isinstance(value, str) or value not in allowed:
            invalid_value(path, "Invalid value %r for %s; expected one of %s"
                          % (value, path, [a for a in allowed if a is not None]))
        return value

    @app.route("/v1/config", methods=["POST"])
    def post_config():
        body = request.get_json(silent=True)
        if body is None:
            body = {}
        if not isinstance(body, dict):
            invalid_value("", "Request body must be a JSON object")
        structure = body.get("structure")
        if structure is None:
            structure = {}
        if not isinstance(structure, dict):
            invalid_value("structure", "structure must be an object")
        stype = check_enum(structure.get("type"), list(STRUCTURE_SM), "structure.type", "npc_station")
        rig = structure.get("rig")
        if rig is not None:
            if not isinstance(rig, str) or rig not in ("t1", "t2"):
                invalid_value("structure.rig", "Invalid value %r for structure.rig; expected null, 't1' or 't2'" % (rig,))
            if stype == "npc_station":
                invalid_value("structure.rig", "npc_station cannot have a rig; structure.rig must be null")
        sec = check_enum(structure.get("security"), list(SECURITY_SEC), "structure.security", "highsec")
        skills_in = body.get("skills")
        if skills_in is None:
            skills_in = {}
        if not isinstance(skills_in, dict):
            invalid_value("skills", "skills must be an object mapping skill names to levels 0-5")
        skills = {}
        for name, level in skills_in.items():
            if level is None:
                level = 0
            if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 5:
                invalid_value("skills.%s" % name, "Skill level for %r must be an integer 0-5, got %r" % (name, level))
            skills[str(name).strip().lower()] = level
        implant = body.get("implant")
        if implant is not None and (not isinstance(implant, str) or implant not in IMPLANT_IM):
            invalid_value("implant", "Invalid value %r for implant; expected null, 'RX-801', 'RX-802' or 'RX-804'"
                          % (implant,))
        stax = body.get("sales_tax")
        if stax is not None:
            if isinstance(stax, bool) or not isinstance(stax, (int, float)) or stax < 0:
                invalid_value("sales_tax", "sales_tax must be a non-negative number")
            stax = norm_tax(stax)
        key = uuid.uuid4().hex
        api_keys[key] = {"type": stype, "rig": rig, "security": sec, "skills": skills, "implant": implant,
                         "sales_tax": stax}
        return jsonify({"key": key}), 201

    def config_yield_fn(cfg):
        skills = cfg["skills"]
        rm = RIG_RM[cfg["rig"]]
        sec = SECURITY_SEC[cfg["security"]]
        sm = STRUCTURE_SM[cfg["type"]]
        im = IMPLANT_IM[cfg["implant"]]
        r = skills.get("reprocessing", 0)
        re_ = skills.get("reprocessing efficiency", 0)
        scrap_lvl = skills.get("scrapmetal processing", skills.get("scrap reprocessing",
                                                                  skills.get("scrap metal processing", 0)))
        scrap = min(55.0, 50.0 + scrap_lvl) / 100.0

        def fn(cls, tid):
            if cls == "scrap":
                return scrap
            op = 0
            if tid is not None:
                sk = sde.processing_skill.get(tid)
                if sk is not None and sk in sde.type_names:
                    op = skills.get(sde.type_names[sk].strip().lower(), 0)
            pct = ((50 + rm) * (1 + sec) * (1 + sm) * (1 + r * 0.03) * (1 + re_ * 0.02)
                   * (1 + op * 0.02) * (1 + im))
            return round(pct, 2) / 100.0
        return fn

    def bad_request(msg):
        raise ApiError(400, "INVALID_FORMAT", msg)

    def hub_prices(market, type_ids):
        """Return {tid: (buy, sell, buy_5pct, sell_5pct)} or None when no data at the hub."""
        if market is None:
            return None
        loc = MARKET_HUBS[market]
        orders = state.combined()
        at_hub = orders[orders["location_id"] == loc] if not orders.empty else orders
        if at_hub.empty:
            return None
        sub = at_hub[at_hub["type_id"].isin(list(type_ids))]
        out = {}
        for tid, grp in sub.groupby("type_id"):
            st = side_stats(grp)
            out[int(tid)] = (st["buy"], st["sell"], st["buy_5pct"], st["sell_5pct"])
        return out

    @app.route("/v1/reprocess", methods=["POST"])
    def post_reprocess():
        sde.load_reprocessing()
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            bad_request("Request body must be a JSON object")
        api_key = request.headers.get("X-API-Key")
        cfg = None
        if api_key is not None:
            cfg = api_keys.get(api_key.strip())
            if cfg is None:
                raise JsonError(401, {"code": "BAD_API_KEY"})
        items = body.get("items")
        if not isinstance(items, dict):
            bad_request("'items' must be an object mapping item names to quantities")
        for name, q in items.items():
            if isinstance(q, bool) or not isinstance(q, int) or q <= 0:
                bad_request("Quantity for %r must be a positive integer, got %r" % (name, q))
        eff = dict(DEFAULT_EFFICIENCY)
        eff_in = body.get("efficiency")
        if eff_in is not None:
            if not isinstance(eff_in, dict):
                bad_request("'efficiency' must be an object")
            for k, v in eff_in.items():
                if k not in eff:
                    continue
                if v is None:
                    continue
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                    bad_request("efficiency.%s must be a number between 0 and 1, got %r" % (k, v))
                eff[k] = float(v)
        drill = body.get("drill_down", False)
        if drill is None:
            drill = False
        if not isinstance(drill, bool):
            bad_request("'drill_down' must be a boolean")
        market = body.get("market")
        if market is not None:
            if not isinstance(market, str) or market.strip().lower() not in MARKET_HUBS:
                bad_request("'market' must be one of Jita, Amarr, Dodixie, Rens, Hek or null")
            market = market.strip().lower()

        inputs = {}
        unknown_names = []
        for name, q in items.items():
            tid = sde.reprocess_by_name.get(str(name).strip().lower())
            if tid is None:
                unknown_names.append(name)
            else:
                inputs[tid] = inputs.get(tid, 0) + q
        if unknown_names:
            raise ApiError(404, "UNKNOWN_ITEMS", sorted(unknown_names))

        if cfg is not None:
            yfn = config_yield_fn(cfg)
        else:
            yfn = lambda cls, tid: eff[cls]
        used = {"ore": [], "gas": [], "scrap": []}

        final = {}
        work = dict(inputs)
        while work:
            nxt = {}
            for tid, qty in work.items():
                mats = sde.materials.get(tid)
                portion = sde.type_portion.get(tid, 1)
                portions = qty // portion if mats else 0
                if portions <= 0:
                    final[tid] = final.get(tid, 0) + qty
                    continue
                leftover = qty - portions * portion
                if leftover:
                    final[tid] = final.get(tid, 0) + leftover
                cls = sde.reprocess_class(tid)
                y = yfn(cls, tid)
                used[cls].append(y)
                for mid, mq in mats:
                    out_q = int(math.floor(mq * portions * y + 1e-9))
                    if out_q > 0:
                        nxt[mid] = nxt.get(mid, 0) + out_q
            work = nxt if drill else {}
            if not drill:
                for mid, q in nxt.items():
                    final[mid] = final.get(mid, 0) + q

        yields = {}
        for cls in ("ore", "gas", "scrap"):
            yields[cls] = round(min(used[cls]) if used[cls] else yfn(cls, None), 4)

        prices = hub_prices(market, set(inputs) | set(final))

        def vol(tid, q):
            return q * sde.type_volume.get(tid, 0.0)

        def totals(d):
            res = {"volume": rnd(sum(vol(t, q) for t, q in d.items()))}
            for i, k in enumerate(("buy", "sell", "buy_5pct", "sell_5pct")):
                if prices is None:
                    res[k] = None
                else:
                    total = 0.0
                    for t, q in d.items():
                        p = prices.get(t)
                        if p is not None and p[i] is not None:
                            total += q * p[i]
                    res[k] = rnd(total)
            return res

        products = {}
        for tid in sorted(final, key=lambda t: sde.type_names.get(t, "")):
            q = final[tid]
            entry = {"quantity": int(q), "volume": rnd(vol(tid, q))}
            for i, k in enumerate(("buy", "sell")):
                if prices is None:
                    entry[k] = None
                else:
                    p = prices.get(tid)
                    entry[k] = rnd(q * p[i]) if p is not None and p[i] is not None else 0.0
            products[sde.type_names[tid]] = entry

        return jsonify({
            "inputs": totals(inputs),
            "outputs": totals(final),
            "yields": yields,
            "products": products,
        }), 201

    @app.route("/v1/compress", methods=["POST"])
    def post_compress():
        sde.load_reprocessing()
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            bad_request("Request body must be a JSON object")
        req = parse_compress_request(body, bad_request)
        orders = state.combined()
        result = solve_compress(sde, state, orders, req)
        return jsonify(result)

    register_profit_routes(app, sde, state, api_keys, config_yield_fn)
    return app


# --------------------------------------------------------------------------
# Compression optimizer
# --------------------------------------------------------------------------
VARIANT_KEYS = ("base", "plus5", "plus10", "plus15")


def _num(v, name, bad, lo=0.0, hi=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or math.isnan(float(v)):
        bad("'%s' must be a number, got %r" % (name, v))
    v = float(v)
    if v < lo or (hi is not None and v > hi):
        bad("'%s' must be between %s and %s, got %r" % (name, lo, hi if hi is not None else "inf", v))
    return v


def parse_compress_request(body, bad):
    mats = body.get("materials")
    if not isinstance(mats, dict) or not mats:
        bad("'materials' must be a non-empty object mapping material names to quantities")
    for name, q in mats.items():
        if isinstance(q, bool) or not isinstance(q, int) or q <= 0:
            bad("Quantity for %r must be a positive integer, got %r" % (name, q))
    hubs = body.get("hubs")
    if hubs is None:
        hubs = [h for h, _ in HUBS]
    if isinstance(hubs, str):
        hubs = [hubs]
    if not isinstance(hubs, list) or not hubs:
        bad("'hubs' must be a non-empty list of hub names")
    hub_ids = []
    for h in hubs:
        if not isinstance(h, str) or h.strip().lower() not in MARKET_HUBS:
            bad("Unknown hub %r; expected one of %s" % (h, sorted(MARKET_HUBS)))
        loc = MARKET_HUBS[h.strip().lower()]
        if loc not in hub_ids:
            hub_ids.append(loc)
    cpm = body.get("cost_per_m3", 0.0)
    cpm = 0.0 if cpm is None else _num(cpm, "cost_per_m3", bad)
    tax = body.get("collateral_tax", 0.0)
    tax = 0.0 if tax is None else _num(tax, "collateral_tax", bad)
    eff = dict(DEFAULT_EFFICIENCY)
    eff_in = body.get("efficiencies", body.get("efficiency"))
    if eff_in is not None:
        if not isinstance(eff_in, dict):
            bad("'efficiencies' must be an object")
        for k, v in eff_in.items():
            if k in eff and v is not None:
                eff[k] = _num(v, "efficiencies.%s" % k, bad, 0.0, 1.0)
    variants = {k: True for k in VARIANT_KEYS}
    var_in = body.get("ore_variants")
    if var_in is not None:
        if not isinstance(var_in, dict):
            bad("'ore_variants' must be an object")
        for k, v in var_in.items():
            if k in variants and v is not None:
                if not isinstance(v, bool):
                    bad("'ore_variants.%s' must be a boolean" % k)
                variants[k] = v
    return {"materials": mats, "hub_ids": hub_ids, "cost_per_m3": cpm, "tax": tax,
            "eff": eff, "variants": variants}


def ore_variant_map(sde):
    """Map ore typeID -> variant key based on yield ratio to the family base ore."""
    cached = getattr(sde, "_variant_map", None)
    if cached is not None:
        return cached
    fams = {}
    for tid, cat in sde.type_category.items():
        if cat != 25 or tid not in sde.materials:
            continue
        name = sde.type_names.get(tid, "")
        for p in ("Batch Compressed ", "Compressed "):
            if name.startswith(p):
                name = name[len(p):]
        words = name.split()
        if not words:
            continue
        portion = sde.type_portion.get(tid, 1)
        tot = sum(q for _, q in sde.materials[tid]) / float(portion)
        fams.setdefault((sde.type_group.get(tid), words[-1]), []).append((tid, len(words), tot))
    out = {}
    for members in fams.values():
        base = min(members, key=lambda m: (m[1], m[2]))
        btot = base[2] or 1.0
        for tid, _, tot in members:
            r = tot / btot
            if r < 1.025:
                out[tid] = "base"
            elif r < 1.075:
                out[tid] = "plus5"
            elif r < 1.125:
                out[tid] = "plus10"
            else:
                out[tid] = "plus15"
    sde._variant_map = out
    return out


def solve_compress(sde, state, orders, req):
    import numpy as np
    from scipy.optimize import milp, LinearConstraint, Bounds

    # Resolve target materials.
    targets = {}
    bad_names = []
    for name, q in req["materials"].items():
        key = str(name).strip().lower()
        tid = sde.reprocess_by_name.get(key)
        if tid is None:
            tid = sde.type_by_name.get(key)
        if tid is None:
            bad_names.append(name)
        else:
            targets[tid] = targets.get(tid, 0) + q
    if bad_names:
        raise ApiError(404, "UNKNOWN_ITEMS", sorted(bad_names))

    hub_ids = req["hub_ids"]
    eff = req["eff"]
    variants = req["variants"]
    cpm = req["cost_per_m3"]
    tax = req["tax"]
    vmap = ore_variant_map(sde)

    at_hubs = orders[orders["location_id"].isin(hub_ids)] if not orders.empty else orders
    sells = at_hubs[(~at_hubs["is_buy_order"]) & (at_hubs["volume_remain"] > 0)] if not at_hubs.empty else at_hubs

    # Candidate ores/gases.
    cands = []
    if not sells.empty:
        for tid, grp in sells.groupby("type_id"):
            tid = int(tid)
            mats = sde.materials.get(tid)
            if not mats:
                continue
            cls = sde.reprocess_class(tid)
            if cls == "scrap":
                continue
            if cls == "ore" and not variants.get(vmap.get(tid, "base"), True):
                continue
            if not any(mid in targets for mid, _ in mats):
                continue
            g = grp.sort_values(["price", "order_id"], kind="mergesort")
            cands.append({
                "tid": tid, "cls": cls, "portion": sde.type_portion.get(tid, 1),
                "unit_vol": sde.type_volume.get(tid, 0.0), "eff": eff[cls], "mats": mats,
                "orders": list(zip(g["price"].astype(float), g["volume_remain"].astype(int),
                                   g["location_id"].astype(int))),
            })
    if not cands:
        raise ApiError(404, "NO_CANDIDATES",
                       "No ore or gas with sell orders in the selected hubs yields the requested materials")
    producible = set()
    for c in cands:
        producible.update(mid for mid, _ in c["mats"])
    missing = [sde.type_names.get(t, str(t)) for t in targets if t not in producible]
    if missing:
        raise ApiError(404, "NO_CANDIDATES",
                       "No ore or gas with sell orders in the selected hubs yields: %s" % ", ".join(sorted(missing)))

    def yield_of(c, portions, q):
        return int(math.floor(portions * q * c["eff"] + 1e-9))

    for c in cands:
        total_units = sum(v for _, v, _ in c["orders"])
        c["max_portions"] = total_units // c["portion"]
        c["coef"] = {mid: q * c["eff"] for mid, q in c["mats"] if mid in targets}
    # Feasibility pre-check.
    for t, need in targets.items():
        avail = sum(yield_of(c, c["max_portions"], q) for c in cands for mid, q in c["mats"] if mid == t)
        if avail < need:
            raise ApiError(400, "INFEASIBLE",
                           "Cannot meet target for %s: requested %d, maximum obtainable from available "
                           "market volume is %d" % (sde.type_names.get(t, str(t)), need, avail))
    cands = [c for c in cands if c["max_portions"] > 0]

    # Build MILP. Variables: n_c (integer portions), x_{c,o} (units bought from order o).
    from scipy.sparse import coo_matrix
    tlist = list(targets)
    trow = {mid: len(cands) + i for i, mid in enumerate(tlist)}
    n_idx = []
    cost, ub, integ = [], [], []
    ri, cj, vals = [], [], []
    for ci, c in enumerate(cands):
        j = len(cost)
        n_idx.append(j)
        cost.append(cpm * c["unit_vol"] * c["portion"])
        ub.append(float(c["max_portions"]))
        integ.append(1)
        ri.append(ci); cj.append(j); vals.append(-float(c["portion"]))
        for mid, a in c["coef"].items():
            ri.append(trow[mid]); cj.append(j); vals.append(a)
        for p, v, _ in c["orders"]:
            j = len(cost)
            cost.append(p * (1.0 + tax))
            ub.append(float(v))
            integ.append(0)
            ri.append(ci); cj.append(j); vals.append(1.0)
    nrows = len(cands) + len(tlist)
    A = coo_matrix((vals, (ri, cj)), shape=(nrows, len(cost))).tocsr()
    rlo = np.array([0.0] * len(cands) + [float(targets[m]) for m in tlist])
    rhi = np.array([0.0] * len(cands) + [np.inf] * len(tlist))
    res = milp(np.array(cost), integrality=np.array(integ),
               bounds=Bounds(np.zeros(len(cost)), np.array(ub)),
               constraints=LinearConstraint(A, rlo, rhi),
               options={"time_limit": 20.0, "mip_rel_gap": 1e-7})
    if res.x is None:
        if res.status == 2:
            raise ApiError(400, "INFEASIBLE", "Cannot meet material targets with available market volume")
        raise ApiError(400, "INFEASIBLE", "Optimizer failed: %s" % res.message)
    portions = [int(round(res.x[n_idx[ci]])) for ci in range(len(cands))]

    # Repair any numeric shortfall by adding cheapest marginal portions.
    def actual_yields():
        out = {}
        for ci, c in enumerate(cands):
            if portions[ci] <= 0:
                continue
            for mid, q in c["mats"]:
                y = yield_of(c, portions[ci], q)
                if y > 0:
                    out[mid] = out.get(mid, 0) + y
        return out

    def marginal_cost(ci):
        c = cands[ci]
        start = portions[ci] * c["portion"]
        need = c["portion"]
        acc, total = 0, 0.0
        for p, v, _ in c["orders"]:
            if start >= v:
                start -= v
                continue
            take = min(v - start, need - acc)
            start = 0
            total += take * p
            acc += take
            if acc >= need:
                break
        return total * (1 + tax) + cpm * c["unit_vol"] * c["portion"]

    for _ in range(10000):
        ys = actual_yields()
        deficit = [t for t in tlist if ys.get(t, 0) < targets[t]]
        if not deficit:
            break
        t = deficit[0]
        opts = [ci for ci, c in enumerate(cands) if t in c["coef"] and portions[ci] < c["max_portions"]]
        if not opts:
            raise ApiError(400, "INFEASIBLE", "Cannot meet material targets with available market volume")
        best = min(opts, key=lambda ci: marginal_cost(ci) / cands[ci]["coef"][t])
        portions[best] += 1

    # Build response.
    buy_list = {}
    items_total = 0.0
    volume_total = 0.0
    for ci, c in enumerate(cands):
        if portions[ci] <= 0:
            continue
        qty = portions[ci] * c["portion"]
        remaining = qty
        per_station = {}
        cost_c = 0.0
        for p, v, loc in c["orders"]:
            if remaining <= 0:
                break
            take = min(v, remaining)
            remaining -= take
            cost_c += take * p
            s = per_station.setdefault(loc, [0, 0.0])
            s[0] += take
            s[1] += take * p
        vol = qty * c["unit_vol"]
        items_total += cost_c
        volume_total += vol
        purchases = {}
        for loc in sorted(per_station, key=lambda l: state.station_name(l)):
            q, tot = per_station[loc]
            purchases[state.station_name(loc)] = {"quantity": int(q), "total": rnd(tot),
                                                  "avg_price": rnd(tot / q if q else 0.0)}
        buy_list[sde.type_names.get(c["tid"], str(c["tid"]))] = {
            "quantity": int(qty), "cost": rnd(cost_c), "volume": rnd(vol),
            "category": c["cls"], "purchases": purchases,
        }
    buy_list = dict(sorted(buy_list.items()))

    ys = actual_yields()
    for t in tlist:
        ys.setdefault(t, 0)
    price_orders = at_hubs[at_hubs["type_id"].isin(list(ys))] if not at_hubs.empty else at_hubs
    p5 = {}
    if not price_orders.empty:
        for tid, grp in price_orders.groupby("type_id"):
            st = side_stats(grp)
            p5[int(tid)] = (st["buy_5pct"], st["sell_5pct"])

    def pr(tid, i):
        v = p5.get(tid, (None, None))[i]
        return v if v is not None else 0.0

    yields = {}
    excess = 0.0
    for mid in sorted(ys, key=lambda t: sde.type_names.get(t, str(t))):
        act = ys[mid]
        tgt = targets.get(mid)
        yields[sde.type_names.get(mid, str(mid))] = {
            "target": tgt, "actual": int(act),
            "buy": rnd(act * pr(mid, 0)), "sell": rnd(act * pr(mid, 1)),
        }
        excess += max(0, act - (tgt or 0)) * pr(mid, 1)
    material_value = sum(q * pr(t, 1) for t, q in targets.items())
    raw_ship = sum(q * sde.type_volume.get(t, 0.0) for t, q in targets.items()) * cpm
    shipping = volume_total * cpm
    coll = items_total * tax
    return {
        "buy_list": buy_list,
        "total": rnd(items_total + shipping + coll),
        "shipping": rnd(shipping),
        "collateral_tax": rnd(coll),
        "items": rnd(items_total),
        "raw_ship": rnd(raw_ship),
        "material_value": rnd(material_value),
        "excess_value": rnd(excess),
        "yields": yields,
    }


# --------------------------------------------------------------------------
# Profit finding (volumes, reprocess, haul, trade)
# --------------------------------------------------------------------------
VOLUME_COLUMNS = ["date", "region_id", "type_id", "average", "highest", "lowest", "count", "volume"]
DEFAULT_SALES_TAX = 0.04


def norm_tax(v):
    """Accept tax either as a fraction (0.04) or a percentage (4)."""
    v = float(v)
    return v / 100.0 if v > 1.0 else v


def price_tick(p):
    e = math.floor(math.log10(p)) if p > 0 else 0
    return max(10.0 ** (e - 3), 0.01), e


def undercut(p):
    """Largest valid (4 significant digit) price strictly below p."""
    p = float(p)
    if p <= 0.01:
        return 0.01
    t, e = price_tick(p)
    c = math.ceil(p / t - 1e-9) * t - t
    if c < 10.0 ** e - 1e-9 and t > 0.01:
        t2 = max(t / 10.0, 0.01)
        c = math.ceil(p / t2 - 1e-9) * t2 - t2
    return round(max(c, 0.01), 2)


def overbid(p):
    """Smallest valid (4 significant digit) price strictly above p."""
    p = float(p)
    if p <= 0:
        return 0.01
    t, _ = price_tick(p)
    c = math.floor(p / t + 1e-9) * t + t
    return round(c, 2)


def parse_volumes(raw):
    text = decompress(raw)
    df = read_csv_text(text, VOLUME_COLUMNS)
    out = pd.DataFrame(index=df.index)
    dates = pd.to_datetime(df["date"].str.strip(), errors="coerce")
    if dates.isna().any():
        idx = dates.isna().idxmax()
        raise ApiError(400, "INVALID_FORMAT",
                       "Column 'date' has invalid date %r at row %d" % (df["date"].iloc[idx], idx + 2))
    out["date"] = dates.dt.normalize()
    for c in ("region_id", "type_id", "count", "volume"):
        out[c] = parse_int_col(df, c)
    for c in ("average", "highest", "lowest"):
        v = pd.to_numeric(df[c].str.strip(), errors="coerce")
        if v.isna().any():
            idx = v.isna().idxmax()
            raise ApiError(400, "INVALID_FORMAT",
                           "Column '%s' has non-numeric value %r at row %d" % (c, df[c].iloc[idx], idx + 2))
        out[c] = v.astype(float)
    return out.reset_index(drop=True)


def volume_stats(state):
    """{(region_id, type_id): (avg_daily_volume, avg_daily_value)} with missing days zero filled."""
    with state.lock:
        if state._vol_stats is not None:
            return state._vol_stats
        df = state.volumes
        stats = {}
        if df is not None and not df.empty:
            ndays = max(1, int((df["date"].max() - df["date"].min()).days) + 1)
            d = df.assign(value=df["average"] * df["volume"])
            g = d.groupby(["region_id", "type_id"]).agg(v=("volume", "sum"), val=("value", "sum"))
            for (r, t), row in g.iterrows():
                stats[(int(r), int(t))] = (float(row["v"]) / ndays, float(row["val"]) / ndays)
        state._vol_stats = stats
        return stats


class Ladder:
    """Cumulative order book ladder for one type/side."""

    def __init__(self, prices, vols):
        import numpy as np
        self.prices = np.asarray(prices, dtype=float)
        v = np.asarray(vols, dtype=float)
        self.cum = np.concatenate([[0.0], np.cumsum(v)])
        self.cval = np.concatenate([[0.0], np.cumsum(v * self.prices)])
        self.total = float(self.cum[-1])

    def value(self, x):
        """Total value of the first x units (x may be fractional); capped at book depth."""
        import numpy as np
        if x <= 0 or len(self.prices) == 0:
            return 0.0
        if x >= self.total:
            return float(self.cval[-1])
        i = int(np.searchsorted(self.cum, x, side="right")) - 1
        return float(self.cval[i] + (x - self.cum[i]) * self.prices[i])

    def price_at(self, n):
        """Price of the order holding the n-th unit."""
        import numpy as np
        i = int(np.searchsorted(self.cum, n, side="left")) - 1
        i = min(max(i, 0), len(self.prices) - 1)
        return float(self.prices[i])


def register_profit_routes(app, sde, state, api_keys, config_yield_fn):
    import numpy as np

    def bad(msg):
        raise ApiError(400, "INVALID_FORMAT", msg)

    def get_cfg():
        api_key = request.headers.get("X-API-Key")
        if api_key is None or not api_key.strip():
            return None
        cfg = api_keys.get(api_key.strip())
        if cfg is None:
            raise JsonError(401, {"code": "BAD_API_KEY"})
        return cfg

    def num_param(v, name, default, lo=0.0, integer=False):
        if v is None or (isinstance(v, str) and v.strip() == ""):
            return default
        if isinstance(v, bool):
            bad("'%s' must be a number" % name)
        if isinstance(v, str):
            try:
                v = float(v.strip())
            except ValueError:
                bad("'%s' must be a number, got %r" % (name, v))
        if not isinstance(v, (int, float)) or math.isnan(float(v)):
            bad("'%s' must be a number, got %r" % (name, v))
        if v < lo:
            bad("'%s' must be >= %s, got %r" % (name, lo, v))
        if integer:
            if float(v) != int(v):
                bad("'%s' must be an integer, got %r" % (name, v))
            return int(v)
        return float(v)

    def bool_param(v, name, default):
        if v is None:
            return default
        if isinstance(v, bool):
            return v
        s = str(v).strip().lower()
        if s in TRUE_STRS:
            return True
        if s in FALSE_STRS:
            return False
        bad("'%s' must be true or false, got %r" % (name, v))

    def hub_param(v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return "jita"
        if not isinstance(v, str) or v.strip().lower() not in MARKET_HUBS:
            bad("'hub' must be one of Jita, Amarr, Dodixie, Rens, Hek; got %r" % (v,))
        return v.strip().lower()

    def tax_param(v, cfg):
        if cfg is not None and cfg.get("sales_tax") is not None:
            return cfg["sales_tax"]
        t = num_param(v, "sales_tax", None)
        return DEFAULT_SALES_TAX if t is None else norm_tax(t)

    def hub_region(loc):
        sysid = sde.station_system.get(loc)
        return sde.system_region.get(sysid) if sysid is not None else None

    def ages_minutes(issued):
        eff = state.effective_ts
        if eff is None:
            return pd.Series(0.0, index=issued.index)
        return (eff - issued).dt.total_seconds() / 60.0

    # ------------------------------------------------------------------
    @app.route("/v1/volumes", methods=["POST"])
    def post_volumes():
        df = parse_volumes(request.get_data())
        mode = (request.args.get("mode") or "replace").strip().lower()
        if mode not in ("replace", "append"):
            bad("mode must be 'replace' or 'append', got %r" % mode)
        with state.lock:
            if mode == "append" and state.volumes is not None and not state.volumes.empty:
                merged = pd.concat([state.volumes, df], ignore_index=True)
                merged = merged.drop_duplicates(["date", "region_id", "type_id"], keep="last")
                state.volumes = merged.reset_index(drop=True)
            else:
                state.volumes = df.drop_duplicates(["date", "region_id", "type_id"], keep="last") \
                    .reset_index(drop=True)
            state._vol_stats = None
        return jsonify({"status": "VOLUME_UPDATED", "count": int(len(df))})

    # ------------------------------------------------------------------
    @app.route("/v1/profit/reprocess", methods=["POST"])
    def profit_reprocess():
        sde.load_reprocessing()
        body = request.get_json(silent=True)
        if body is None:
            body = {}
        if not isinstance(body, dict):
            bad("Request body must be a JSON object")
        cfg = get_cfg()
        k = num_param(body.get("k"), "k", 5, integer=True)
        hub = hub_param(body.get("hub"))
        sort_by = body.get("sort_by") or "profit"
        if sort_by not in ("roi", "profit"):
            bad("'sort_by' must be 'roi' or 'profit', got %r" % (sort_by,))
        tax = tax_param(body.get("sales_tax"), cfg)
        if cfg is not None:
            eff = config_yield_fn(cfg)("scrap", None)
        else:
            eff = num_param(body.get("scrap_efficiency"), "scrap_efficiency", DEFAULT_EFFICIENCY["scrap"])
            if eff > 1:
                eff /= 100.0
        loc = MARKET_HUBS[hub]
        orders = state.combined()
        at = orders[(orders["location_id"] == loc) & (orders["volume_remain"] > 0)] if not orders.empty else orders
        sells = at[~at["is_buy_order"]]
        buys = at[at["is_buy_order"]]
        buy_ladders = {}
        for tid, g in buys.groupby("type_id"):
            g = g.sort_values(["price", "order_id"], ascending=[False, True], kind="mergesort")
            buy_ladders[int(tid)] = Ladder(g["price"].tolist(), g["volume_remain"].tolist())

        results = []
        for tid, g in sells.groupby("type_id"):
            tid = int(tid)
            name = sde.type_names.get(tid)
            mats = sde.materials.get(tid)
            if not name or not mats or sde.reprocess_class(tid) != "scrap":
                continue
            mats = [(m, q) for m, q in mats if m in buy_ladders]
            if not mats:
                continue
            portion = sde.type_portion.get(tid, 1)
            g = g.sort_values(["price", "order_id"], kind="mergesort")
            sl = Ladder(g["price"].tolist(), g["volume_remain"].tolist())
            pmax = int(sl.total) // portion
            if pmax <= 0:
                continue

            def marginal(P):
                v = sum(buy_ladders[m].value(q * eff * P) - buy_ladders[m].value(q * eff * (P - 1))
                        for m, q in mats)
                c = sl.value(P * portion) - sl.value((P - 1) * portion)
                return v * (1 - tax) - c * (1 + tax)

            if marginal(1) <= 0:
                continue
            lo, hi = 1, pmax
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if marginal(mid) > 0:
                    lo = mid
                else:
                    hi = mid - 1

            def actual(P):
                v = sum(buy_ladders[m].value(math.floor(q * eff * P + 1e-9)) for m, q in mats)
                c = sl.value(P * portion)
                return v, c, v * (1 - tax) - c * (1 + tax)

            P = lo
            value, cost, profit = actual(P)
            # Floor rounding can leave a slightly unprofitable tail; shrink if needed.
            tries = 0
            while profit <= 0 and P > 1 and tries < 64:
                P = max(1, P // 2) if tries > 8 else P - 1
                value, cost, profit = actual(P)
                tries += 1
            if profit <= 0 or cost <= 0:
                continue
            qty = P * portion
            results.append({
                "item": name,
                "quantity": int(qty),
                "cost": cost,
                "value": value,
                "profit": profit,
                "roi": profit / cost * 100.0,
                "max_price": sl.price_at(qty),
            })
        results.sort(key=lambda r: (-r[sort_by], r["item"]))
        results = results[:k] if k >= 0 else results
        items = [{"item": r["item"], "quantity": r["quantity"], "cost": rnd(r["cost"]),
                  "value": rnd(r["value"]), "profit": rnd(r["profit"]), "roi": rnd(r["roi"]),
                  "max_price": rnd(r["max_price"])} for r in results]
        return jsonify({
            "cost": rnd(sum(r["cost"] for r in results)),
            "revenue": rnd(sum(r["value"] for r in results)),
            "profit": rnd(sum(r["profit"] for r in results)),
            "items": items,
        })

    # ------------------------------------------------------------------
    jump_graph = {}

    def systems_within(start, max_jumps):
        if not jump_graph:
            jumps = sde._read("mapSolarSystemJumps", ["fromSolarSystemID", "toSolarSystemID"])
            for a, b in zip(jumps["fromSolarSystemID"].astype(int), jumps["toSolarSystemID"].astype(int)):
                jump_graph.setdefault(a, set()).add(b)
                jump_graph.setdefault(b, set()).add(a)
        dist = {start: 0}
        frontier = [start]
        for d in range(1, max_jumps + 1):
            nxt = []
            for s in frontier:
                for n in jump_graph.get(s, ()):
                    if n not in dist:
                        dist[n] = d
                        nxt.append(n)
            frontier = nxt
            if not frontier:
                break
        return dist

    @app.route("/v1/profit/haul", methods=["GET"])
    def profit_haul():
        sde.load_reprocessing()
        a = request.args
        cfg = get_cfg()
        hub = hub_param(a.get("hub"))
        capacity = num_param(a.get("capacity"), "capacity", None)
        shipping = num_param(a.get("shipping"), "shipping", 350.0)
        max_jumps = num_param(a.get("max_jumps"), "max_jumps", 5, integer=True)
        margin = num_param(a.get("margin"), "margin", 20.0, lo=-1e18)
        include_hubs = bool_param(a.get("include_hubs"), "include_hubs", False)
        daily_value = num_param(a.get("daily_value"), "daily_value", 1e9)
        optimize = (a.get("optimize") or "m3").strip().lower()
        if optimize not in ("m3", "roi", "profit"):
            bad("'optimize' must be one of m3, roi, profit; got %r" % optimize)
        tax = tax_param(a.get("sales_tax"), cfg)

        loc = MARKET_HUBS[hub]
        region = hub_region(loc)
        hub_sys = sde.station_system.get(loc)
        in_range = systems_within(hub_sys, max_jumps)
        vstats = volume_stats(state)
        orders = state.combined()
        orders = orders[orders["volume_remain"] > 0] if not orders.empty else orders
        hub_orders = orders[orders["location_id"] == loc]
        hub_sells = hub_orders[~hub_orders["is_buy_order"]]
        hub_buys = hub_orders[hub_orders["is_buy_order"]]
        best_sell = hub_sells.groupby("type_id")["price"].min().to_dict() if not hub_sells.empty else {}
        best_buy = hub_buys.groupby("type_id")["price"].max().to_dict() if not hub_buys.empty else {}

        src = orders[(~orders["is_buy_order"]) & (orders["location_id"] != loc)
                     & (orders["system_id"].isin(list(in_range)))]
        if not include_hubs:
            src = src[~src["location_id"].isin(list(MARKET_HUBS.values()))]

        lots = []
        sell_prices = {}
        buy_caps = {}
        for tid, g in src.groupby("type_id"):
            tid = int(tid)
            name = sde.type_names.get(tid)
            if not name:
                continue
            st = vstats.get((region, tid), (0.0, 0.0))
            if st[1] < daily_value:
                continue
            if tid in best_sell:
                sp = undercut(best_sell[tid])
            elif tid in best_buy:
                sp = float(best_buy[tid])
                bb = hub_buys[hub_buys["type_id"] == tid]
                buy_caps[tid] = int(bb[bb["price"] == bb["price"].max()]["volume_remain"].sum())
            else:
                continue
            sell_prices[tid] = sp
            vol = sde.type_volume.get(tid, 0.0)
            for p, v, l in zip(g["price"].astype(float), g["volume_remain"].astype(int),
                               g["location_id"].astype(int)):
                buy_cost = p * (1 + tax)
                unit_profit = sp * (1 - tax) - buy_cost - shipping * vol
                if buy_cost <= 0 or unit_profit <= 0:
                    continue
                m = unit_profit / buy_cost * 100.0
                if m < margin:
                    continue
                if optimize == "m3":
                    key = unit_profit / vol if vol > 0 else float("inf")
                elif optimize == "roi":
                    key = m
                else:
                    key = unit_profit * v
                lots.append((key, name, p, tid, v, l, vol, unit_profit))
        lots.sort(key=lambda x: (-x[0], x[1], x[2]))

        remaining = capacity if capacity is not None else float("inf")
        bought = {}  # tid -> qty
        purchases = {}  # loc -> {tid: [qty, total]}
        total_cost = 0.0
        total_ship = 0.0
        for key, name, p, tid, v, l, vol, up in lots:
            q = v
            if vol > 0:
                if remaining != float("inf"):
                    q = min(q, int(math.floor(remaining / vol + 1e-9)))
            if tid in buy_caps:
                q = min(q, buy_caps[tid] - bought.get(tid, 0))
            if q <= 0:
                continue
            remaining -= q * vol
            bought[tid] = bought.get(tid, 0) + q
            e = purchases.setdefault(l, {}).setdefault(tid, [0, 0.0])
            e[0] += q
            e[1] += q * p
            total_cost += q * p
            total_ship += q * vol * shipping

        purchases_out = {}
        for l in sorted(purchases, key=lambda x: state.station_name(x)):
            lst = [{"item": sde.type_names[t], "quantity": int(qv[0]), "total": rnd(qv[1])}
                   for t, qv in purchases[l].items()]
            lst.sort(key=lambda r: r["item"])
            purchases_out[state.station_name(l)] = lst
        sales = {}
        revenue = 0.0
        age = ages_minutes(hub_sells["issued"]) if not hub_sells.empty else None
        for tid in sorted(bought, key=lambda t: sde.type_names[t]):
            q = bought[tid]
            sp = sell_prices[tid]
            rev = q * sp
            revenue += rev
            comp = {"5_minutes": 0, "1_hour": 0, "1_day": 0}
            if age is not None:
                ta = age[hub_sells["type_id"] == tid]
                comp = {"5_minutes": int((ta <= 5).sum()), "1_hour": int((ta <= 60).sum()),
                        "1_day": int((ta <= 1440).sum())}
            sales[sde.type_names[tid]] = {
                "sell_price": rnd(sp),
                "total": int(q),
                "volume": rnd(q * sde.type_volume.get(tid, 0.0)),
                "revenue": rnd(rev),
                "competition": comp,
            }
        profit = revenue * (1 - tax) - total_cost * (1 + tax) - total_ship
        return jsonify({
            "cost": rnd(total_cost),
            "revenue": rnd(revenue),
            "profit": rnd(profit),
            "purchases": purchases_out,
            "sales": sales,
        })

    # ------------------------------------------------------------------
    @app.route("/v1/profit/trade", methods=["POST"])
    def profit_trade():
        body = request.get_json(silent=True)
        if body is None:
            body = {}
        if not isinstance(body, dict):
            bad("Request body must be a JSON object")
        cfg = get_cfg()
        hub = hub_param(body.get("hub"))
        margin = num_param(body.get("margin"), "margin", 20.0, lo=-1e18)
        sorting = body.get("sorting_by", body.get("sort_by")) or "ppu"
        if sorting not in ("ppu", "margin", "daily"):
            bad("'sorting_by' must be one of ppu, margin, daily; got %r" % (sorting,))
        k = num_param(body.get("k"), "k", 5, integer=True)
        daily_traded = num_param(body.get("daily_traded"), "daily_traded", 1e8)
        daily_volume = num_param(body.get("daily_volume"), "daily_volume", 5.0)
        window = num_param(body.get("competition_window"), "competition_window", 1440.0)
        max_bc = num_param(body.get("buy_competition"), "buy_competition", 3, integer=True)
        max_sc = num_param(body.get("sell_competition"), "sell_competition", 3, integer=True)
        tax = tax_param(body.get("sales_tax"), cfg)

        loc = MARKET_HUBS[hub]
        region = hub_region(loc)
        vstats = volume_stats(state)
        orders = state.combined()
        at = orders[(orders["location_id"] == loc) & (orders["volume_remain"] > 0)] if not orders.empty else orders
        if at.empty:
            return jsonify({})
        at = at.assign(age=ages_minutes(at["issued"]))
        res = []
        for tid, g in at.groupby("type_id"):
            tid = int(tid)
            name = sde.type_names.get(tid)
            if not name:
                continue
            b = g[g["is_buy_order"]]
            s = g[~g["is_buy_order"]]
            if b.empty or s.empty:
                continue
            avg_vol, avg_val = vstats.get((region, tid), (0.0, 0.0))
            if avg_val < daily_traded or avg_vol < daily_volume:
                continue
            bc = int((b["age"] <= window).sum())
            sc = int((s["age"] <= window).sum())
            if bc > max_bc or sc > max_sc:
                continue
            bp = overbid(float(b["price"].max()))
            sp = undercut(float(s["price"].min()))
            ppu = sp - bp
            if bp <= 0 or ppu <= 0:
                continue
            m = ppu / bp * 100.0
            if m < margin:
                continue
            res.append({
                "name": name,
                "margin": m, "value": avg_val, "volume": avg_vol, "ppu": ppu,
                "buy_competition": bc, "sell_competition": sc,
                "buy_price": bp, "sell_price": sp,
                "daily_profit": avg_vol * 0.10 * ppu * (1 - tax),
            })
        key = {"ppu": "ppu", "margin": "margin", "daily": "daily_profit"}[sorting]
        res.sort(key=lambda r: (-r[key], r["name"]))
        out = {}
        for r in res[:k]:
            out[r["name"]] = {
                "margin": rnd(r["margin"]), "value": rnd(r["value"]), "volume": rnd(r["volume"]),
                "ppu": rnd(r["ppu"]), "buy_competition": r["buy_competition"],
                "sell_competition": r["sell_competition"], "buy_price": rnd(r["buy_price"]),
                "sell_price": rnd(r["sell_price"]), "daily_profit": rnd(r["daily_profit"]),
            }
        return jsonify(out)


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
