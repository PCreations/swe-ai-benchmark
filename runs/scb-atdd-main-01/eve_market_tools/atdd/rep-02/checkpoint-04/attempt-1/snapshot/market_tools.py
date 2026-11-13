"""Market tooling API server (stdlib only).

Run: python market_tools.py --sde sde/ [--port 8000] [--address 0.0.0.0]
"""

import argparse
import bz2
import csv
import gzip
import io
import json
import math
import os
import secrets
import sys
import threading
import zlib
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from fractions import Fraction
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
VOLUME_SCHEMA = {
    "date": "date",
    "region_id": "int",
    "type_id": "int",
    "average": "float",
    "highest": "float",
    "lowest": "float",
    "count": "int",
    "volume": "int",
}
HISTORY_DAYS = 30

HUBS = [
    ("jita", "Jita IV - Moon 4 - Caldari Navy Assembly Plant"),
    ("amarr", "Amarr VIII (Oris) - Emperor Family Academy"),
    ("dodixie", "Dodixie IX - Moon 20 - Federation Navy Assembly Plant"),
    ("rens", "Rens VI - Moon 8 - Brutor Tribe Treasury"),
    ("hek", "Hek VIII - Moon 12 - Boundless Creation Factory"),
]


REPROCESSING_SKILL_ATTR = "790"  # reprocessingSkillType
ASTEROID_CATEGORY = 25  # ore, ice, compressed ore/ice
SHIP_CATEGORY = 6
GAS_GROUPS = {"Harvestable Cloud", "Compressed Gas"}

DEFAULT_EFFICIENCY = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}
MARKET_NAMES = {key: key for key, _ in HUBS}

STRUCTURE_SM = {"npc_station": 0.0, "citadel": 0.0, "athanor": 0.02, "tatara": 0.055}
RIG_RM = {None: 0, "t1": 1, "t2": 3}
SECURITY_SEC = {"highsec": 0.0, "lowsec": 0.06, "nullsec": 0.12}
IMPLANT_IM = {None: 0.0, "RX-801": 0.01, "RX-802": 0.02, "RX-804": 0.04}


class ApiError(Exception):
    def __init__(self, status, error, details, payload=None):
        super().__init__(details)
        self.status = status
        self.error = error
        self.details = details
        self.payload = payload  # overrides the default error body when set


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
        self.jumps = {}  # system_id -> set of adjacent system ids
        jpath = os.path.join(directory, "mapSolarSystemJumps.csv.bz2")
        if os.path.exists(jpath):
            for row in _read_bz2_csv(jpath):
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
                self.jumps.setdefault(a, set()).add(b)
                self.jumps.setdefault(b, set()).add(a)

        # ---- reprocessing data
        self.type_group = {}  # type_id -> group_id
        self.type_volume = {}  # type_id -> volume
        self.type_portion = {}  # type_id -> portion size
        self.type_by_name = {}  # name -> type_id
        published_names = {}
        for row in _read_bz2_csv(os.path.join(directory, "invTypes.csv.bz2")):
            tid = int(row["typeID"])
            self.type_group[tid] = _to_int(row["groupID"], 0)
            self.type_volume[tid] = _to_float(row["volume"], 0.0)
            self.type_portion[tid] = max(_to_int(row["portionSize"], 1), 1)
            name = row["typeName"]
            if row.get("published") == "1":
                published_names.setdefault(name, tid)
            else:
                self.type_by_name.setdefault(name, tid)
        self.type_by_name.update(published_names)
        self.groups = {}  # group_id -> (category_id, name)
        for row in _read_bz2_csv(os.path.join(directory, "invGroups.csv.bz2")):
            self.groups[int(row["groupID"])] = (
                _to_int(row["categoryID"], 0),
                row["groupName"],
            )
        self.materials = {}  # type_id -> [(material_id, qty)]
        for row in _read_bz2_csv(os.path.join(directory, "invTypeMaterials.csv.bz2")):
            self.materials.setdefault(int(row["typeID"]), []).append(
                (int(row["materialTypeID"]), int(row["quantity"]))
            )
        self.reprocessing_skill = {}  # type_id -> skill type_id
        path = os.path.join(directory, "dgmTypeAttributes.csv.bz2")
        with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader)
            i_t = header.index("typeID")
            i_a = header.index("attributeID")
            i_i = header.index("valueInt")
            i_f = header.index("valueFloat")
            for rec in reader:
                if rec[i_a] != REPROCESSING_SKILL_ATTR:
                    continue
                raw = rec[i_i] if rec[i_i] not in ("", "None") else rec[i_f]
                val = _to_float(raw, None)
                if val is not None:
                    self.reprocessing_skill[int(rec[i_t])] = int(val)
        self.packaged_volumes = {}  # group name -> packaged volume
        yml = os.path.join(directory, "ship_volumes.yaml")
        if os.path.exists(yml):
            with open(yml, encoding="utf-8") as fh:
                for line in fh:
                    line = line.split("#", 1)[0].strip()
                    if ":" not in line:
                        continue
                    k, v = line.rsplit(":", 1)
                    val = _to_float(v.strip().strip("'\""), None)
                    if val is not None:
                        self.packaged_volumes[k.strip().strip("'\"")] = val

    def category(self, type_id):
        return self.groups.get(self.type_group.get(type_id), (None, ""))[0]

    def group_name(self, type_id):
        return self.groups.get(self.type_group.get(type_id), (None, ""))[1]

    def reprocess_class(self, type_id):
        gname = self.group_name(type_id)
        if gname in GAS_GROUPS:
            return "gas"
        if self.category(type_id) == ASTEROID_CATEGORY:
            return "ore"
        return "scrap"

    def volume(self, type_id):
        if self.category(type_id) == SHIP_CATEGORY:
            pv = self.packaged_volumes.get(self.group_name(type_id))
            if pv is not None:
                return pv
        return self.type_volume.get(type_id, 0.0)


def _to_int(v, default):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _to_float(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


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
    "date": lambda v: date.fromisoformat(v.strip()[:10]),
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
        self.configs = {}  # api key -> reprocessing config
        self.history = {}  # (region_id, type_id) -> {date: (average, volume)}
        self.history_last = None  # latest date in the volume upload
        self.effective_ts = None  # latest issued timestamp of last price upload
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
            if rows:
                self.effective_ts = max(r["issued"] for r in rows)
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

    # ---- configuration / reprocessing
    def post_config(self, body):
        data = _parse_json(body, allow_empty=True)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            _invalid("", "Request body must be a JSON object")
        structure = data.get("structure")
        if structure is None:
            structure = {}
        if not isinstance(structure, dict):
            _invalid("structure", "structure must be an object or null")
        stype = structure.get("type")
        if stype is None:
            stype = "npc_station"
        if not isinstance(stype, str) or stype not in STRUCTURE_SM:
            _invalid(
                "structure.type",
                f"Invalid structure type {stype!r}; expected one of "
                + ", ".join(STRUCTURE_SM),
            )
        rig = structure.get("rig")
        if not (rig is None or (isinstance(rig, str) and rig in RIG_RM)):
            _invalid("structure.rig", f"Invalid rig {rig!r}; expected null, t1 or t2")
        if stype == "npc_station" and rig is not None:
            _invalid("structure.rig", "npc_station cannot have a rig; use null")
        sec = structure.get("security")
        if sec is None:
            sec = "highsec"
        if not isinstance(sec, str) or sec not in SECURITY_SEC:
            _invalid(
                "structure.security",
                f"Invalid security {sec!r}; expected highsec, lowsec or nullsec",
            )
        skills = data.get("skills")
        if skills is None:
            skills = {}
        if not isinstance(skills, dict):
            _invalid("skills", "skills must be an object mapping names to levels")
        clean_skills = {}
        for name, level in skills.items():
            if level is None:
                level = 0
            if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 5:
                _invalid(
                    f"skills.{name}",
                    f"Invalid level {level!r} for skill {name!r}; expected integer 0-5",
                )
            clean_skills[name] = level
        implant = data.get("implant")
        if not (implant is None or (isinstance(implant, str) and implant in IMPLANT_IM)):
            _invalid(
                "implant",
                f"Invalid implant {implant!r}; expected null, RX-801, RX-802 or RX-804",
            )
        config = {
            "type": stype,
            "rig": rig,
            "security": sec,
            "skills": clean_skills,
            "implant": implant,
        }
        key = secrets.token_urlsafe(24)
        with self.lock:
            self.configs[key] = config
        return 201, {"key": key}

    def _config_yield(self, config, kind, type_id):
        """Yield (percent, 2 decimals) for a category under a stored config."""
        skills = config["skills"]
        if kind == "scrap":
            level = skills.get("Scrapmetal Processing", 0)
            return round(min(50.0 + level, 55.0), 2)
        op = 0
        skill_id = self.sde.reprocessing_skill.get(type_id) if type_id else None
        if skill_id is not None:
            skill_name = self.sde.types.get(skill_id)
            if skill_name is not None:
                op = skills.get(skill_name, 0)
        y = (
            (50 + RIG_RM[config["rig"]])
            * (1 + SECURITY_SEC[config["security"]])
            * (1 + STRUCTURE_SM[config["type"]])
            * (1 + skills.get("Reprocessing", 0) * 0.03)
            * (1 + skills.get("Reprocessing Efficiency", 0) * 0.02)
            * (1 + op * 0.02)
            * (1 + IMPLANT_IM[config["implant"]])
        )
        return round(y, 2)

    def post_reprocess(self, body, api_key):
        config = None
        if api_key is not None:
            with self.lock:
                config = self.configs.get(api_key)
            if config is None:
                raise ApiError(
                    401, "BAD_API_KEY", "Invalid API key", payload={"code": "BAD_API_KEY"}
                )
        data = _parse_json(body)
        if not isinstance(data, dict):
            raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
        items = data.get("items")
        if not isinstance(items, dict) or not items:
            raise ApiError(400, "INVALID_FORMAT", "items must be a non-empty object")
        for name, q in items.items():
            if isinstance(q, bool) or not isinstance(q, int) or q <= 0:
                raise ApiError(
                    400,
                    "INVALID_FORMAT",
                    f"Quantity for {name!r} must be a positive integer",
                )
        eff_in = data.get("efficiency")
        if eff_in is None:
            eff_in = {}
        if not isinstance(eff_in, dict):
            raise ApiError(400, "INVALID_FORMAT", "efficiency must be an object")
        efficiency = dict(DEFAULT_EFFICIENCY)
        for k, v in eff_in.items():
            if k not in efficiency:
                raise ApiError(400, "INVALID_FORMAT", f"Unknown efficiency key {k!r}")
            if v is None:
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                raise ApiError(
                    400, "INVALID_FORMAT", f"efficiency.{k} must be a number in 0-1"
                )
            efficiency[k] = float(v)
        drill = data.get("drill_down", False)
        if drill is None:
            drill = False
        if not isinstance(drill, bool):
            raise ApiError(400, "INVALID_FORMAT", "drill_down must be a boolean")
        market = data.get("market")
        if market is not None:
            if not isinstance(market, str) or market.strip().lower() not in MARKET_NAMES:
                raise ApiError(
                    400,
                    "INVALID_FORMAT",
                    f"Invalid market {market!r}; expected Jita, Amarr, Dodixie, Rens, Hek or null",
                )
            market = market.strip().lower()

        unknown = sorted(n for n in items if n not in self.sde.type_by_name)
        if unknown:
            raise ApiError(404, "UNKNOWN_ITEMS", unknown)

        inputs = {}
        for name, q in items.items():
            tid = self.sde.type_by_name[name]
            inputs[tid] = inputs.get(tid, 0) + q

        used = {"ore": [], "gas": [], "scrap": []}

        def yield_fraction(tid):
            kind = self.sde.reprocess_class(tid)
            if config is None:
                frac = efficiency[kind]
                used[kind].append(frac)
                return frac, None
            pct = self._config_yield(config, kind, tid)
            used[kind].append(pct / 100.0)
            return pct / 100.0, int(round(pct * 100))  # hundredths of a percent

        def reprocess_once(stock, only_reprocessable_changes):
            """Reprocess every full portion in stock; return (new_stock, changed)."""
            out = {}
            changed = False

            def add(tid, q):
                if q > 0:
                    out[tid] = out.get(tid, 0) + q

            for tid, q in stock.items():
                mats = self.sde.materials.get(tid)
                portion = self.sde.type_portion.get(tid, 1)
                portions = q // portion
                if not mats or portions <= 0:
                    add(tid, q)
                    continue
                changed = True
                frac, hundredths = yield_fraction(tid)
                for mid, mq in _sum_materials(mats, portions):
                    if hundredths is not None:
                        got = mq * hundredths // 10000
                    else:
                        got = math.floor(mq * frac + 1e-9)
                    add(mid, got)
                add(tid, q - portions * portion)
            return out, changed

        products, _ = reprocess_once(inputs, False)
        if drill:
            for _ in range(100):
                products, changed = reprocess_once(products, True)
                if not changed:
                    break

        if config is None:
            yields = dict(efficiency)
        else:
            yields = {}
            for kind in ("ore", "gas", "scrap"):
                if used[kind]:
                    yields[kind] = min(used[kind])
                else:
                    yields[kind] = self._config_yield(config, kind, None) / 100.0

        prices = self._hub_prices(market, set(inputs) | set(products))

        def summarize(stock):
            vol = sum(q * self.sde.volume(t) for t, q in stock.items())
            res = {"volume": round(vol, 2)}
            for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
                if prices is None:
                    res[k] = None
                else:
                    res[k] = round(
                        sum(
                            q * (prices.get(t, {}).get(k) or 0.0)
                            for t, q in stock.items()
                        ),
                        2,
                    )
            return res

        prod_out = {}
        for tid, q in products.items():
            entry = {
                "quantity": q,
                "volume": round(q * self.sde.volume(tid), 2),
                "buy": None,
                "sell": None,
            }
            if prices is not None:
                p = prices.get(tid, {})
                for k in ("buy", "sell"):
                    entry[k] = round(q * p[k], 2) if p.get(k) is not None else None
            prod_out[self.sde.types[tid]] = entry

        return 201, {
            "inputs": summarize(inputs),
            "outputs": summarize(products),
            "yields": yields,
            "products": prod_out,
        }

    def _hub_prices(self, market, type_ids):
        """Per-type hub prices for the market, or None if no data/market."""
        if market is None:
            return None
        sid = self.hub_ids.get(market)
        with self.lock:
            has_book = market in self.books
            orders = [o for o in self.all_orders() if o["location_id"] == sid]
        if not orders and not has_book:
            return None
        by_type = group_by(orders, "type_id")
        out = {}
        for tid in type_ids:
            st = type_stats(by_type.get(tid, []))
            out[tid] = {k: st[k] for k in ("buy", "sell", "buy_5pct", "sell_5pct")}
        return out


    # ---- volumes / profit finding
    def post_volumes(self, body):
        rows = parse_gz_csv(body, VOLUME_SCHEMA)
        history = {}
        for r in rows:
            day = history.setdefault((r["region_id"], r["type_id"]), {})
            prev = day.get(r["date"])
            if prev is None:
                day[r["date"]] = (r["average"], r["volume"])
            else:  # duplicate day: merge volumes, volume-weighted average
                vol = prev[1] + r["volume"]
                avg = (prev[0] * prev[1] + r["average"] * r["volume"]) / vol if vol else r["average"]
                day[r["date"]] = (avg, vol)
        last = max((r["date"] for r in rows), default=None)
        with self.lock:
            self.history = history
            self.history_last = last
        return 200, {"status": "VOLUME_UPDATED", "count": len(rows)}

    def _daily_stats(self, region_id, type_id):
        """(avg daily units, avg daily ISK value) over the last 30 days, 0-filled."""
        days = self.history.get((region_id, type_id))
        if not days or self.history_last is None:
            return 0.0, 0.0
        start = self.history_last - timedelta(days=HISTORY_DAYS - 1)
        units = value = 0.0
        for d, (avg, vol) in days.items():
            if start <= d <= self.history_last:
                units += vol
                value += avg * vol
        return units / HISTORY_DAYS, value / HISTORY_DAYS

    def _hub_key(self, hub):
        if hub is None:
            hub = "jita"
        if not isinstance(hub, str) or hub.strip().lower() not in self.hub_ids:
            raise ApiError(
                400, "INVALID_FORMAT",
                f"Invalid hub {hub!r}; expected one of " + ", ".join(k for k, _ in HUBS),
            )
        return hub.strip().lower()

    def _api_config(self, api_key):
        if api_key is None:
            return None
        with self.lock:
            config = self.configs.get(api_key)
        if config is None:
            raise ApiError(401, "BAD_API_KEY", "Invalid API key", payload={"code": "BAD_API_KEY"})
        return config

    def _age_minutes(self, o):
        if self.effective_ts is None:
            return 0.0
        return (self.effective_ts - o["issued"]).total_seconds() / 60.0

    def _competition(self, orders, window):
        return sum(1 for o in orders if self._age_minutes(o) <= window)

    def post_profit_reprocess(self, body, api_key):
        config = self._api_config(api_key)
        data = _parse_json(body, allow_empty=True) or {}
        if not isinstance(data, dict):
            raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
        hub = self._hub_key(data.get("hub"))
        k = _num_field(data, "k", 10, integer=True)
        sort_by = data.get("sort_by") or "profit"
        if sort_by not in ("roi", "profit"):
            raise ApiError(400, "INVALID_FORMAT", "sort_by must be 'roi' or 'profit'")
        tax = _num_field(data, "sales_tax", 0.04)
        eff = _num_field(data, "scrap_efficiency", DEFAULT_EFFICIENCY["scrap"])
        if config is not None:
            eff = self._config_yield(config, "scrap", None) / 100.0
            if config.get("sales_tax") is not None:
                tax = config["sales_tax"]
        sid = self.hub_ids[hub]
        with self.lock:
            orders = [o for o in self.all_orders() if o["location_id"] == sid]
        sde = self.sde
        buys_by_type = {}
        sells_by_type = {}
        for o in orders:
            if o["volume_remain"] <= 0:
                continue
            target = buys_by_type if o["is_buy_order"] else sells_by_type
            target.setdefault(o["type_id"], []).append(o)
        books = {
            t: sorted(([o["price"], o["volume_remain"]] for o in os_), key=lambda x: -x[0])
            for t, os_ in buys_by_type.items()
        }

        def sell_into(book, qty):
            """Value of selling qty units into a (copied) buy book."""
            total = 0.0
            for price, vol in book:
                if qty <= 0:
                    break
                take = min(qty, vol)
                total += take * price
                qty -= take
            return total

        results = []
        for tid, sos in sells_by_type.items():
            name = sde.types.get(tid)
            if not name or sde.reprocess_class(tid) != "scrap":
                continue
            mats = sde.materials.get(tid)
            if not mats:
                continue
            per_portion = [(m, q * eff) for m, q in _sum_materials(mats, 1) if m in books]
            per_portion = [(m, y) for m, y in per_portion if y > 0]
            if not per_portion:
                continue
            portion = sde.type_portion.get(tid, 1)
            # working copy of remaining buy depth per material
            depth = {m: [list(x) for x in books[m]] for m, _ in per_portion}
            levels = {m: 0 for m, _ in per_portion}
            sos = sorted(sos, key=lambda o: (o["price"], o["order_id"]))
            bought = 0  # units
            cost = 0.0
            max_price = None
            carry = 0  # units left from a partially used sell order
            for o in sos:
                avail = o["volume_remain"] + carry
                stop = False
                while avail >= portion:
                    # marginal value per portion at current buy levels
                    unit_val = 0.0
                    cap = None
                    for m, y in per_portion:
                        lv = depth[m]
                        i = levels[m]
                        if i >= len(lv):
                            continue
                        unit_val += lv[i][0] * y
                        n_fit = int(lv[i][1] // y)
                        cap = n_fit if cap is None else min(cap, n_fit)
                    if unit_val <= 0:
                        stop = True
                        break
                    n = avail // portion
                    if cap is not None:
                        n = min(n, max(cap, 1))
                    # marginal value of n portions, exact against the depth
                    value_n = 0.0
                    for m, y in per_portion:
                        need = y * n
                        lv = depth[m]
                        i = levels[m]
                        while need > 1e-12 and i < len(lv):
                            take = min(need, lv[i][1])
                            value_n += take * lv[i][0]
                            need -= take
                            lv[i][1] -= take
                            if lv[i][1] <= 1e-12:
                                i += 1
                        levels[m] = i
                    units = n * portion
                    price_n = units * o["price"]
                    if value_n * (1 - tax) - price_n * (1 + tax) <= 0:
                        stop = True
                        break
                    bought += units
                    cost += price_n
                    max_price = o["price"]
                    avail -= units
                if stop:
                    break
                carry = avail
            if bought <= 0:
                continue
            portions = bought // portion
            value = 0.0
            for m, y in per_portion:
                qty = math.floor(portions * y + 1e-9)
                value += sell_into(books[m], qty)
            profit = value * (1 - tax) - cost * (1 + tax)
            if profit <= 0:
                continue
            results.append({
                "item": name,
                "quantity": bought,
                "cost": round(cost, 2),
                "value": round(value, 2),
                "profit": round(profit, 2),
                "roi": round(profit / cost * 100, 4) if cost else 0.0,
                "max_price": max_price,
                "_p": profit,
                "_r": profit / cost if cost else float("inf"),
                "_c": cost,
                "_v": value,
            })
        key = "_p" if sort_by == "profit" else "_r"
        results.sort(key=lambda r: (-r[key], r["item"]))
        results = results[: max(k, 0)]
        out = {
            "cost": round(sum(r["_c"] for r in results), 2),
            "revenue": round(sum(r["_v"] for r in results), 2),
            "profit": round(sum(r["_p"] for r in results), 2),
            "items": [{k2: v for k2, v in r.items() if not k2.startswith("_")} for r in results],
        }
        return 200, out

    def _systems_within(self, origin, max_jumps):
        dist = {origin: 0}
        frontier = [origin]
        for d in range(1, max_jumps + 1):
            nxt = []
            for s in frontier:
                for t in self.sde.jumps.get(s, ()):
                    if t not in dist:
                        dist[t] = d
                        nxt.append(t)
            frontier = nxt
            if not frontier:
                break
        return dist

    def get_profit_haul(self, params, api_key):
        config = self._api_config(api_key)
        hub = self._hub_key(params.get("hub"))
        capacity = _param_num(params, "capacity", float("inf"))
        shipping = _param_num(params, "shipping", 350.0)
        max_jumps = int(_param_num(params, "max_jumps", 5))
        min_margin = _param_num(params, "margin", 20.0)
        daily_value = _param_num(params, "daily_value", 1e9)
        include_hubs = str(params.get("include_hubs", "false")).strip().lower() in (
            "true", "1", "yes", "t", "y")
        optimize = (params.get("optimize") or "profit").strip().lower()
        if optimize not in ("m3", "roi", "profit"):
            raise ApiError(400, "INVALID_FORMAT", "optimize must be m3, roi or profit")
        tax = _param_num(params, "sales_tax", 0.04)
        if config is not None and config.get("sales_tax") is not None:
            tax = config["sales_tax"]
        sde = self.sde
        hub_sid = self.hub_ids[hub]
        hub_sys = sde.stations[hub_sid][1]
        region = sde.system_region.get(hub_sys)
        reach = self._systems_within(hub_sys, max_jumps)
        other_hubs = {s for k2, s in self.hub_ids.items() if k2 != hub}
        with self.lock:
            orders = self.all_orders()
            hub_orders = [o for o in orders if o["location_id"] == hub_sid]
            hub_sells = {}
            hub_buys = {}
            for o in hub_orders:
                if o["volume_remain"] <= 0:
                    continue
                (hub_buys if o["is_buy_order"] else hub_sells).setdefault(
                    o["type_id"], []).append(o)
            stats = {}
            sell_price = {}
            for tid in set(hub_sells) | set(hub_buys):
                if not sde.types.get(tid):
                    continue
                cand = None
                if tid in hub_sells:
                    cand = undercut(min(o["price"] for o in hub_sells[tid]))
                if tid in hub_buys:
                    bb = max(o["price"] for o in hub_buys[tid])
                    if cand is None or bb >= cand:
                        cand = bb
                if cand is None or cand <= 0:
                    continue
                sell_price[tid] = cand
                stats[tid] = self._daily_stats(region, tid)
        units = []  # (metric, tid, order, unit profit, vol)
        for o in orders:
            if o["is_buy_order"] or o["volume_remain"] <= 0:
                continue
            loc = o["location_id"]
            if loc == hub_sid or (not include_hubs and loc in other_hubs):
                continue
            if o["system_id"] not in reach:
                continue
            tid = o["type_id"]
            sp = sell_price.get(tid)
            if sp is None or stats[tid][1] < daily_value:
                continue
            buy_cost = o["price"] * (1 + tax)
            net = sp * (1 - tax)
            if buy_cost <= 0:
                continue
            margin = (net - buy_cost) / buy_cost * 100
            if margin < min_margin:
                continue
            vol = sde.volume(tid)
            up = net - buy_cost - vol * shipping
            if up <= 0:
                continue
            if optimize == "m3":
                metric = up / vol if vol > 0 else float("inf")
            elif optimize == "roi":
                metric = up / (buy_cost + vol * shipping)
            else:
                metric = up
            units.append((metric, sde.types[tid], o["price"], o["order_id"], o, up, vol))
        units.sort(key=lambda u: (-u[0], u[1], u[2], u[3]))
        remaining = capacity
        purchases = {}
        sales = {}
        cost = revenue = profit = 0.0
        for metric, name, price, _oid, o, up, vol in units:
            if vol > 0:
                if remaining < vol - 1e-9:
                    continue
                qty = min(o["volume_remain"], int(math.floor(remaining / vol + 1e-9)))
            else:
                qty = o["volume_remain"]
            if qty <= 0:
                continue
            remaining -= qty * vol
            tid = o["type_id"]
            st_name = self.station_name(o["location_id"])
            plist = purchases.setdefault(st_name, {})
            p = plist.setdefault(name, {"item": name, "quantity": 0, "total": 0.0})
            p["quantity"] += qty
            p["total"] += qty * price
            sp = sell_price[tid]
            s = sales.setdefault(name, {"tid": tid, "sell_price": sp, "total": 0,
                                        "volume": 0.0, "revenue": 0.0})
            s["total"] += qty
            s["volume"] += qty * vol
            s["revenue"] += qty * sp
            cost += qty * price
            revenue += qty * sp
            profit += qty * up
        sales_out = {}
        for name in sorted(sales):
            s = sales[name]
            comp_orders = hub_sells.get(s["tid"], [])
            sales_out[name] = {
                "sell_price": s["sell_price"],
                "total": s["total"],
                "volume": round(s["volume"], 2),
                "revenue": round(s["revenue"], 2),
                "competition": {
                    "5_minutes": self._competition(comp_orders, 5),
                    "1_hour": self._competition(comp_orders, 60),
                    "1_day": self._competition(comp_orders, 1440),
                },
            }
        purchases_out = {}
        for st_name in sorted(purchases):
            items = sorted(purchases[st_name].values(), key=lambda p: (-p["total"], p["item"]))
            purchases_out[st_name] = [
                {"item": p["item"], "quantity": p["quantity"], "total": round(p["total"], 2)}
                for p in items
            ]
        return 200, {
            "cost": round(cost, 2),
            "revenue": round(revenue, 2),
            "profit": round(profit, 2),
            "purchases": purchases_out,
            "sales": sales_out,
        }

    def post_profit_trade(self, body, api_key):
        config = self._api_config(api_key)
        data = _parse_json(body, allow_empty=True) or {}
        if not isinstance(data, dict):
            raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
        hub = self._hub_key(data.get("hub"))
        min_margin = _num_field(data, "margin", 20.0)
        sorting = data.get("sorting_by") or data.get("sort_by") or "ppu"
        if sorting not in ("ppu", "margin", "daily"):
            raise ApiError(400, "INVALID_FORMAT", "sorting_by must be ppu, margin or daily")
        k = _num_field(data, "k", 5, integer=True)
        daily_traded = _num_field(data, "daily_traded", 100e6)
        daily_volume = _num_field(data, "daily_volume", 5.0)
        window = _num_field(data, "competition_window", 1440.0)
        max_buy = _num_field(data, "buy_competition", 3, integer=True)
        max_sell = _num_field(data, "sell_competition", 3, integer=True)
        tax = _num_field(data, "sales_tax", 0.04)
        if config is not None and config.get("sales_tax") is not None and "sales_tax" not in data:
            tax = config["sales_tax"]
        sde = self.sde
        hub_sid = self.hub_ids[hub]
        region = sde.system_region.get(sde.stations[hub_sid][1])
        with self.lock:
            orders = [o for o in self.all_orders()
                      if o["location_id"] == hub_sid and o["volume_remain"] > 0]
            by_type = group_by(orders, "type_id")
            results = []
            for tid, tos in by_type.items():
                name = sde.types.get(tid)
                if not name:
                    continue
                buys = [o for o in tos if o["is_buy_order"]]
                sells = [o for o in tos if not o["is_buy_order"]]
                if not buys or not sells:
                    continue
                bp = overbid(max(o["price"] for o in buys))
                sp = undercut(min(o["price"] for o in sells))
                if bp <= 0:
                    continue
                ppu = sp - bp
                margin = ppu / bp * 100
                if margin < min_margin:
                    continue
                vol, val = self._daily_stats(region, tid)
                if vol < daily_volume or val < daily_traded:
                    continue
                bc = self._competition(buys, window)
                sc = self._competition(sells, window)
                if bc > max_buy or sc > max_sell:
                    continue
                daily_profit = vol * 0.10 * ppu * (1 - tax)
                results.append({
                    "name": name,
                    "margin": margin,
                    "value": val,
                    "volume": vol,
                    "ppu": ppu,
                    "buy_competition": bc,
                    "sell_competition": sc,
                    "buy_price": bp,
                    "sell_price": sp,
                    "daily_profit": daily_profit,
                })
        key = {"ppu": "ppu", "margin": "margin", "daily": "daily_profit"}[sorting]
        results.sort(key=lambda r: (-r[key], r["name"]))
        out = {}
        for r in results[: max(k, 0)]:
            name = r.pop("name")
            out[name] = {
                k2: (round(v, 2) if isinstance(v, float) else v) for k2, v in r.items()
            }
        return 200, out

    # ---- compression optimizer
    def _variant_of(self, type_id):
        """Return 'base', 'plus5', 'plus10' or 'plus15' for an ore type."""
        cache = self.__dict__.setdefault("_variant_cache", {})
        if type_id in cache:
            return cache[type_id]
        sde = self.sde
        name = sde.types.get(type_id, "")
        prefix = ""
        rest = name
        for p in ("Batch Compressed ", "Compressed "):
            if rest.startswith(p):
                prefix, rest = p, rest[len(p):]
                break
        variant = "base"
        words = rest.split(" ", 1)
        if len(words) == 2:
            base_tid = sde.type_by_name.get(prefix + words[1])
            if base_tid is None:
                base_tid = sde.type_by_name.get(words[1])
            if base_tid is not None and sde.materials.get(base_tid):
                mine = sum(q for _, q in sde.materials.get(type_id, [])) / sde.type_portion.get(type_id, 1)
                base = sum(q for _, q in sde.materials[base_tid]) / sde.type_portion.get(base_tid, 1)
                if base > 0 and mine > 0:
                    ratio = mine / base
                    if ratio < 1.025:
                        variant = "base"
                    elif ratio < 1.075:
                        variant = "plus5"
                    elif ratio < 1.125:
                        variant = "plus10"
                    else:
                        variant = "plus15"
        cache[type_id] = variant
        return variant

    def _material_price(self, tid, hub_keys, field, by_loc):
        order_keys = list(hub_keys) + [k for k, _ in HUBS if k not in hub_keys]
        for key in order_keys:
            sid = self.hub_ids.get(key)
            if sid is None:
                continue
            tos = [o for o in by_loc.get(sid, []) if o["type_id"] == tid]
            if not tos:
                continue
            val = type_stats(tos)[field]
            if val is not None:
                return val
        return 0.0

    def post_compress(self, body):
        data = _parse_json(body)
        if not isinstance(data, dict):
            raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
        materials = data.get("materials")
        if not isinstance(materials, dict) or not materials:
            raise ApiError(400, "INVALID_FORMAT", "materials must be a non-empty object")
        for name, q in materials.items():
            if isinstance(q, bool) or not isinstance(q, (int, float)) or q < 0 or q != int(q):
                raise ApiError(
                    400, "INVALID_FORMAT", f"Quantity for {name!r} must be a non-negative integer"
                )
        hubs = data.get("hubs")
        if hubs is None:
            hubs = ["jita"]
        if isinstance(hubs, str):
            hubs = [hubs]
        if not isinstance(hubs, list) or not all(isinstance(h, str) for h in hubs):
            raise ApiError(400, "INVALID_FORMAT", "hubs must be a list of hub names")
        hub_keys = []
        for h in hubs:
            k = h.strip().lower()
            if k not in hub_keys:
                hub_keys.append(k)

        def num(key, default):
            v = data.get(key)
            if v is None:
                return default
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                raise ApiError(400, "INVALID_FORMAT", f"{key} must be a non-negative number")
            return float(v)

        cost_per_m3 = num("cost_per_m3", 0.0)
        coll_rate = num("collateral_tax", 0.0)
        eff_in = data.get("efficiencies") or {}
        if not isinstance(eff_in, dict):
            raise ApiError(400, "INVALID_FORMAT", "efficiencies must be an object")
        efficiency = dict(DEFAULT_EFFICIENCY)
        for k, v in eff_in.items():
            if v is None:
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                raise ApiError(400, "INVALID_FORMAT", f"efficiencies.{k} must be a number in 0-1")
            efficiency[k] = float(v)
        var_in = data.get("ore_variants")
        variants = {"base": True, "plus5": True, "plus10": True, "plus15": True}
        if var_in is not None:
            if not isinstance(var_in, dict):
                raise ApiError(400, "INVALID_FORMAT", "ore_variants must be an object")
            for k, v in var_in.items():
                if k in variants and v is not None:
                    variants[k] = bool(v)

        unknown = sorted(n for n in materials if n not in self.sde.type_by_name)
        if unknown:
            raise ApiError(404, "UNKNOWN_ITEMS", unknown)
        targets = {}
        for name, q in materials.items():
            tid = self.sde.type_by_name[name]
            targets[tid] = targets.get(tid, 0) + int(q)

        sde = self.sde
        with self.lock:
            orders = self.all_orders()
        by_loc = group_by(orders, "location_id")
        hub_rank = {}
        for i, key in enumerate(hub_keys):
            sid = self.hub_ids.get(key)
            if sid is not None and sid not in hub_rank:
                hub_rank[sid] = i

        # ---- candidates
        sells_by_type = {}
        for sid in hub_rank:
            for o in by_loc.get(sid, []):
                if o["is_buy_order"] or o["volume_remain"] <= 0:
                    continue
                sells_by_type.setdefault(o["type_id"], []).append(o)
        cands = []
        for tid, sos in sells_by_type.items():
            kind = sde.reprocess_class(tid)
            if kind not in ("ore", "gas"):
                continue
            mats = sde.materials.get(tid)
            if not mats:
                continue
            if kind == "ore" and not variants.get(self._variant_of(tid), True):
                continue
            mat_q = dict(_sum_materials(mats, 1))
            if not any(mat_q.get(m, 0) > 0 for m, t in targets.items()):
                continue
            eff = efficiency.get(kind, DEFAULT_EFFICIENCY[kind])
            sos = sorted(sos, key=lambda o: (o["price"], hub_rank[o["location_id"]], o["order_id"]))
            portion = sde.type_portion.get(tid, 1)
            total_units = sum(o["volume_remain"] for o in sos)
            cands.append({
                "tid": tid,
                "kind": kind,
                "eff": eff,
                "eff_exact": Fraction(repr(eff)),
                "mats": mat_q,
                "orders": sos,
                "portion": portion,
                "maxp": total_units // portion,
                "vol": sde.volume(tid),
            })
        cands.sort(key=lambda c: c["tid"])
        missing = [
            sde.types[m] for m in targets
            if not any(c["mats"].get(m, 0) > 0 for c in cands)
        ]
        if missing:
            raise ApiError(
                404, "NO_CANDIDATES",
                "No ore or gas candidates with sell orders in the selected hubs "
                "yield: " + ", ".join(sorted(missing)),
            )

        def yield_of(c, m, n):
            q = c["mats"].get(m, 0)
            if q <= 0 or n <= 0:
                return 0
            return math.floor(n * q * c["eff_exact"])

        def unit_cost(c, price):
            return price * (1.0 + coll_rate) + c["vol"] * cost_per_m3

        def cost_for(c, n):
            units = n * c["portion"]
            total = 0.0
            for o in c["orders"]:
                if units <= 0:
                    break
                take = min(units, o["volume_remain"])
                total += take * unit_cost(c, o["price"])
                units -= take
            return total

        active = {m: t for m, t in targets.items() if t > 0}
        short = []
        for m, t in active.items():
            got = sum(yield_of(c, m, c["maxp"]) for c in cands)
            if got < t:
                short.append(f"{sde.types[m]} (need {t}, max {got})")
        if short:
            raise ApiError(
                400, "INFEASIBLE",
                "Available market volume cannot meet targets: " + ", ".join(sorted(short)),
            )

        # ---- LP relaxation over order-book segments
        mlist = sorted(active)
        n_by = {id(c): 0 for c in cands}
        if mlist:
            cols, costs, ubs, owner = [], [], [], []
            for ci, c in enumerate(cands):
                coef = [c["mats"].get(m, 0) * c["eff"] / c["portion"] / active[m] for m in mlist]
                if not any(coef):
                    continue
                segs = {}
                for o in c["orders"]:
                    segs[o["price"]] = segs.get(o["price"], 0) + o["volume_remain"]
                for price in sorted(segs):
                    cols.append(coef)
                    costs.append(unit_cost(c, price))
                    ubs.append(float(segs[price]))
                    owner.append(ci)
            x = _lp_cover(cols, costs, ubs, [1.0] * len(mlist))
            units = [0.0] * len(cands)
            if x is not None:
                for j, v in enumerate(x):
                    units[owner[j]] += v
            n = [
                min(c["maxp"], max(0, math.ceil(units[i] / c["portion"] - 1e-7)))
                for i, c in enumerate(cands)
            ]

            def deficits(nv):
                out = {}
                for m in mlist:
                    got = sum(yield_of(c, m, nv[i]) for i, c in enumerate(cands))
                    if got < active[m]:
                        out[m] = active[m] - got
                return out

            # repair: add portions where marginal cost per covered deficit is lowest
            deficit = deficits(n)
            guard = 0
            while deficit and guard < 100000:
                guard += 1
                best = None
                for i, c in enumerate(cands):
                    if n[i] >= c["maxp"]:
                        continue
                    gain = 0.0
                    for m, d in deficit.items():
                        g = yield_of(c, m, n[i] + 1) - yield_of(c, m, n[i])
                        gain += min(g, d) / active[m]
                    if gain <= 0:
                        continue
                    score = (cost_for(c, n[i] + 1) - cost_for(c, n[i])) / gain
                    if best is None or score < best[0]:
                        best = (score, i)
                if best is None:
                    n = [c["maxp"] for c in cands]
                    break
                n[best[1]] += 1
                deficit = deficits(n)

            # prune: drop portions that are not needed, most expensive first
            while True:
                best = None
                for i, c in enumerate(cands):
                    if n[i] <= 0:
                        continue
                    trial = list(n)
                    trial[i] -= 1
                    if deficits(trial):
                        continue
                    saving = cost_for(c, n[i]) - cost_for(c, n[i] - 1)
                    if best is None or saving > best[0]:
                        best = (saving, i)
                if best is None:
                    break
                n[best[1]] -= 1
            n = _branch_and_bound(cands, active, mlist, n, yield_of, cost_for, unit_cost)
            n_by = {id(c): n[i] for i, c in enumerate(cands)}

        # ---- build response
        buy_list = {}
        items_total = 0.0
        volume_total = 0.0
        actual = {}
        for c in cands:
            np_ = n_by[id(c)]
            if np_ <= 0:
                continue
            qty = np_ * c["portion"]
            remaining = qty
            per_station = {}
            for o in c["orders"]:
                if remaining <= 0:
                    break
                take = min(remaining, o["volume_remain"])
                st = per_station.setdefault(o["location_id"], [0, 0.0])
                st[0] += take
                st[1] += take * o["price"]
                remaining -= take
            cost = sum(v[1] for v in per_station.values())
            vol = qty * c["vol"]
            items_total += cost
            volume_total += vol
            purchases = {}
            for loc in sorted(per_station, key=lambda s: hub_rank.get(s, 0)):
                q, tot = per_station[loc]
                purchases[self.station_name(loc)] = {
                    "quantity": q,
                    "total": round(tot, 2),
                    "avg_price": round(tot / q, 2) if q else 0.0,
                }
            buy_list[sde.types[c["tid"]]] = {
                "quantity": qty,
                "cost": round(cost, 2),
                "volume": round(vol, 6),
                "category": c["kind"],
                "purchases": purchases,
            }
            for m in c["mats"]:
                actual[m] = actual.get(m, 0) + yield_of(c, m, np_)

        shipping = volume_total * cost_per_m3
        coll = items_total * coll_rate
        yields = {}
        raw_ship = 0.0
        material_value = 0.0
        excess_value = 0.0
        for m in sorted(set(actual) | set(targets), key=lambda t: sde.types[t]):
            got = actual.get(m, 0)
            buy5 = self._material_price(m, hub_keys, "buy_5pct", by_loc)
            sell5 = self._material_price(m, hub_keys, "sell_5pct", by_loc)
            target = targets.get(m)
            if target is not None:
                raw_ship += target * sde.volume(m) * cost_per_m3
                material_value += target * sell5
            excess_value += max(got - (target or 0), 0) * sell5
            yields[sde.types[m]] = {
                "target": target,
                "actual": got,
                "buy": round(got * buy5, 2),
                "sell": round(got * sell5, 2),
            }
        return 200, {
            "buy_list": buy_list,
            "total": round(items_total + shipping + coll, 2),
            "shipping": round(shipping, 2),
            "collateral_tax": round(coll, 2),
            "items": round(items_total, 2),
            "raw_ship": round(raw_ship, 2),
            "material_value": round(material_value, 2),
            "excess_value": round(excess_value, 2),
            "yields": yields,
        }


def _branch_and_bound(cands, active, mlist, incumbent, yield_of, cost_for, unit_cost,
                      max_nodes=20000, time_limit=4.0):
    """Improve an integer portion vector by LP-based branch and bound.

    Variables are portion counts per candidate; yields are exact floors at
    integer points and linear (an over-estimate) in the LP relaxation.
    """
    import time as _time

    deadline = _time.monotonic() + time_limit
    k = len(cands)
    # merged order book segments per candidate: [(unit cost, units)]
    books = []
    for c in cands:
        segs = {}
        for o in c["orders"]:
            segs[o["price"]] = segs.get(o["price"], 0) + o["volume_remain"]
        books.append([(unit_cost(c, p), segs[p]) for p in sorted(segs)])
    lin = [[c["mats"].get(m, 0) * c["eff"] for m in mlist] for c in cands]
    useful = [any(v > 0 for v in lin[i]) for i in range(k)]

    def feasible(nv):
        for m in mlist:
            if sum(yield_of(c, m, nv[i]) for i, c in enumerate(cands)) < active[m]:
                return False
        return True

    def total_cost(nv):
        return sum(cost_for(c, nv[i]) for i, c in enumerate(cands) if nv[i])

    best_n = list(incumbent)
    best_cost = total_cost(best_n) if feasible(best_n) else float("inf")

    def solve_node(lo, hi):
        """Return (bound, n_relaxed) or None if infeasible."""
        need = [float(active[m]) for m in mlist]
        base = 0.0
        cols, costs, ubs, owner = [], [], [], []
        for i, c in enumerate(cands):
            if hi[i] <= 0:
                continue
            if lo[i] == hi[i]:
                base += cost_for(c, lo[i])
                for r, m in enumerate(mlist):
                    need[r] -= yield_of(c, m, lo[i])
                continue
            if lo[i]:
                base += cost_for(c, lo[i])
                for r in range(len(mlist)):
                    need[r] -= lin[i][r] * lo[i]
            portion = c["portion"]
            start, end = lo[i] * portion, hi[i] * portion
            pos = 0
            for uc, units in books[i]:
                a, b = max(pos, start), min(pos + units, end)
                pos += units
                if b > a:
                    cols.append(i)
                    costs.append(uc * portion)
                    ubs.append((b - a) / portion)
                    owner.append(i)
                if pos >= end:
                    break
        rows = [r for r in range(len(mlist)) if need[r] > 1e-9]
        n_rel = [float(v) for v in lo]
        if not rows:
            return base, n_rel
        if not cols:
            return None
        colv = [[lin[i][r] / need[r] for r in rows] for i in cols]
        if all(not any(v) for v in colv):
            return None
        x = _lp_cover(colv, costs, ubs, [1.0] * len(rows))
        if x is None:
            return None
        for r_i, r in enumerate(rows):
            got = sum(colv[j][r_i] * x[j] for j in range(len(x)))
            if got < 1.0 - 1e-6:
                return None
        obj = base + sum(costs[j] * x[j] for j in range(len(x)))
        for j, v in enumerate(x):
            n_rel[owner[j]] += v
        return obj, n_rel

    import heapq

    lo0 = [0] * k
    hi0 = [cands[i]["maxp"] if useful[i] else 0 for i in range(k)]
    root = solve_node(lo0, hi0)
    heap = []
    counter = 0
    if root is not None:
        heap.append((root[0], counter, lo0, hi0, root[1]))
    nodes = 0

    def tol(cost):
        return max(0.005, 1e-9 * abs(cost)) if cost < float("inf") else 0.0

    dive = []  # children evaluated in this round; the best one is plunged into

    def push(lo, hi):
        res = solve_node(lo, hi)
        if res is None or res[0] >= best_cost - tol(best_cost):
            return
        dive.append((res[0], lo, hi, res[1]))

    while nodes < max_nodes and _time.monotonic() < deadline:
        if dive:
            # plunge into the last-pushed child (rounded up / upper split),
            # keep the others in the best-first queue
            chosen = dive.pop()
            for d in dive:
                counter += 1
                heapq.heappush(heap, (d[0], counter, d[1], d[2], d[3]))
            dive.clear()
            bound, lo, hi, n_rel = chosen
        else:
            if not heap:
                break
            bound, _, lo, hi, n_rel = heapq.heappop(heap)
            if bound >= best_cost - tol(best_cost):
                break  # best-first: no remaining node can improve meaningfully
        nodes += 1
        if bound >= best_cost - tol(best_cost):
            continue
        frac_i, frac_v = -1, 0.0
        for i in range(k):
            f = n_rel[i] - math.floor(n_rel[i] + 1e-7)
            if f > 1e-7 and min(f, 1 - f) > frac_v:
                frac_i, frac_v = i, min(f, 1 - f)
        if frac_i >= 0:
            v = n_rel[frac_i]
            fl = math.floor(v)
            down_hi = list(hi)
            down_hi[frac_i] = fl
            up_lo = list(lo)
            up_lo[frac_i] = fl + 1
            # explore the rounded-up branch first (more likely feasible)
            if fl >= lo[frac_i]:
                push(lo, down_hi)
            if fl + 1 <= hi[frac_i]:
                push(up_lo, hi)
            continue
        nv = [int(math.floor(v + 1e-7)) for v in n_rel]
        if feasible(nv):
            cost = total_cost(nv)
            if cost < best_cost:
                best_cost, best_n = cost, nv
            continue
        # integral but floors fall short: split a free variable three ways
        free = [i for i in range(k) if lo[i] < hi[i] and nv[i] > 0]
        if not free:
            free = [i for i in range(k) if lo[i] < hi[i]]
            if not free:
                continue
        i = max(free, key=lambda j: nv[j])
        v = nv[i]
        for lo_v, hi_v in ((lo[i], v - 1), (v, v), (v + 1, hi[i])):
            if lo_v < lo[i] or hi_v > hi[i] or lo_v > hi_v:
                continue
            nlo, nhi = list(lo), list(hi)
            nlo[i], nhi[i] = lo_v, hi_v
            push(nlo, nhi)
    return best_n


def _lp_cover(cols, costs, ubs, b, max_iter=200000):
    """Solve min c.x s.t. sum_j cols[j][i] x_j >= b_i, 0 <= x_j <= ubs[j].

    Bounded-variable two-phase tableau simplex.  Returns x or None.
    """
    m = len(b)
    n = len(cols)
    if m == 0 or n == 0:
        return [0.0] * n
    INF = float("inf")
    N = n + 2 * m  # structural, surplus, artificial
    ub = list(ubs) + [INF] * m + [INF] * m
    T = []
    for i in range(m):
        row = [cols[j][i] for j in range(n)] + [0.0] * (2 * m)
        row[n + i] = -1.0
        row[n + m + i] = 1.0
        T.append(row)
    basis = [n + m + i for i in range(m)]
    beta = list(b)
    at_upper = [False] * N
    is_basic = [False] * N
    for j in basis:
        is_basic[j] = True
    eps = 1e-9

    def run(cost, barred):
        d = list(cost)
        for i in range(m):
            cb = cost[basis[i]]
            if cb:
                row = T[i]
                for j in range(N):
                    d[j] -= cb * row[j]
        it = 0
        while it < max_iter:
            it += 1
            bland = it > 5000
            enter, best = -1, 0.0
            for j in range(N):
                if is_basic[j] or j in barred:
                    continue
                dj = d[j]
                if (not at_upper[j] and dj < -eps) or (at_upper[j] and dj > eps):
                    if bland:
                        enter = j
                        break
                    if abs(dj) > best:
                        best, enter = abs(dj), j
            if enter < 0:
                return True
            delta = -1.0 if at_upper[enter] else 1.0
            t = ub[enter]
            leave, leave_upper = -1, False
            for i in range(m):
                a = T[i][enter] * delta
                if a > eps:
                    lim = beta[i] / a
                    up = False
                elif a < -eps and ub[basis[i]] < INF:
                    lim = (ub[basis[i]] - beta[i]) / (-a)
                    up = True
                else:
                    continue
                if lim < 0:
                    lim = 0.0
                if lim < t or (leave < 0 and lim == t):
                    t, leave, leave_upper = lim, i, up
            if t == INF:
                return False
            for i in range(m):
                beta[i] -= T[i][enter] * delta * t
            if leave < 0:
                at_upper[enter] = not at_upper[enter]
                continue
            start = ub[enter] if at_upper[enter] else 0.0
            old = basis[leave]
            is_basic[old] = False
            at_upper[old] = leave_upper
            basis[leave] = enter
            is_basic[enter] = True
            at_upper[enter] = False
            beta[leave] = start + delta * t
            prow = T[leave]
            piv = prow[enter]
            for j in range(N):
                prow[j] /= piv
            for i in range(m):
                if i == leave:
                    continue
                f = T[i][enter]
                if f:
                    row = T[i]
                    for j in range(N):
                        row[j] -= f * prow[j]
            f = d[enter]
            if f:
                for j in range(N):
                    d[j] -= f * prow[j]
        return False

    phase1 = [0.0] * (n + m) + [1.0] * m
    if not run(phase1, set()):
        return None
    if sum(beta[i] for i in range(m) if basis[i] >= n + m) > 1e-6:
        return None
    for j in range(n + m, N):
        ub[j] = 0.0
    phase2 = list(costs) + [0.0] * (2 * m)
    run(phase2, set(range(n + m, N)))
    x = [0.0] * n
    for j in range(n):
        if at_upper[j]:
            x[j] = ub[j]
    for i in range(m):
        if basis[i] < n:
            x[basis[i]] = max(beta[i], 0.0)
    return x


def _sig_step(p):
    """Price tick for a price with 4 significant digits (left-hand side)."""
    e = math.floor(math.log10(p))
    return Decimal(10) ** (e - 3)


def undercut(price):
    """Largest price with at most 4 significant digits strictly below price."""
    p = Decimal(repr(float(price)))
    if p <= 0:
        return float(price)
    step = _sig_step(p)
    v = (p / step).to_integral_value(rounding=ROUND_CEILING) * step - step
    if v > 0 and _sig_step(v) < step:
        step = _sig_step(v)
        v = (p / step).to_integral_value(rounding=ROUND_CEILING) * step - step
    return float(v)


def overbid(price):
    """Smallest price with at most 4 significant digits strictly above price."""
    p = Decimal(repr(float(price)))
    if p <= 0:
        return float(price)
    step = _sig_step(p)
    v = (p / step).to_integral_value(rounding=ROUND_FLOOR) * step + step
    return float(v)


def _num_field(data, key, default, integer=False):
    v = data.get(key)
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        raise ApiError(400, "INVALID_FORMAT", f"{key} must be a non-negative number")
    return int(v) if integer else float(v)


def _param_num(params, key, default):
    v = params.get(key)
    if v is None or str(v).strip() == "":
        return default
    try:
        f = float(v)
    except ValueError:
        raise ApiError(400, "INVALID_FORMAT", f"{key} must be a number")
    if f < 0 or math.isnan(f):
        raise ApiError(400, "INVALID_FORMAT", f"{key} must be a non-negative number")
    return f


def _sum_materials(mats, portions):
    totals = {}
    for mid, mq in mats:
        totals[mid] = totals.get(mid, 0) + mq * portions
    return list(totals.items())


def _invalid(path, message):
    raise ApiError(
        404,
        "INVALID_VALUE",
        message,
        payload={"code": "INVALID_VALUE", "path": path, "message": message},
    )


def _parse_json(body, allow_empty=False):
    if not body or not body.strip():
        if allow_empty:
            return None
        raise ApiError(400, "INVALID_FORMAT", "Request body is empty")
    try:
        return json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ApiError(400, "INVALID_FORMAT", f"Invalid JSON body: {exc}")


# --------------------------------------------------------------------------- HTTP
def _request_params(parsed, headers):
    params = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
    # header options as fallback
    for key in ("market", "mode", "location_id"):
        if key not in params:
            hv = headers.get(key) or headers.get(f"X-{key}")
            if hv is not None:
                params[key] = hv
    return params


def dispatch(app, method, path, headers, body):
    """Route one request; returns (status, payload)."""
    parsed = urlparse(path)
    parts = [p for p in parsed.path.split("/") if p]
    params = _request_params(parsed, headers)
    try:
        if len(parts) < 2 or parts[0] != "v1":
            raise ApiError(404, "NOT_FOUND", f"No route for {parsed.path}")
        route = parts[1:]
        if method == "POST" and route == ["prices"]:
            status, payload = app.post_prices(body, params)
        elif method == "POST" and route == ["stations"]:
            status, payload = app.post_stations(body, params)
        elif method == "POST" and route == ["config"]:
            status, payload = app.post_config(body)
        elif method == "POST" and route == ["compress"]:
            status, payload = app.post_compress(body)
        elif method == "POST" and route == ["reprocess"]:
            status, payload = app.post_reprocess(
                body, headers.get("X-API-Key")
            )
        elif method == "POST" and route == ["volumes"]:
            status, payload = app.post_volumes(body)
        elif method == "POST" and route == ["profit", "reprocess"]:
            status, payload = app.post_profit_reprocess(
                body, headers.get("X-API-Key")
            )
        elif method == "POST" and route == ["profit", "trade"]:
            status, payload = app.post_profit_trade(
                body, headers.get("X-API-Key")
            )
        elif method == "GET" and route == ["profit", "haul"]:
            status, payload = app.get_profit_haul(
                params, headers.get("X-API-Key")
            )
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
        status = exc.status
        payload = exc.payload or {"error": exc.error, "details": exc.details}
    except Exception as exc:  # pragma: no cover
        status, payload = 500, {"error": "INTERNAL_ERROR", "details": str(exc)}
    return status, payload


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

        def _dispatch(self, method):
            body = b""
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                body = self.rfile.read(length)
            status, payload = dispatch(app, method, self.path, self.headers, body)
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
