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
                elif method == "POST" and route == ["config"]:
                    status, payload = app.post_config(body)
                elif method == "POST" and route == ["reprocess"]:
                    status, payload = app.post_reprocess(
                        body, self.headers.get("X-API-Key")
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
