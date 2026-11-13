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
import secrets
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
    def __init__(self, status, error, details, payload=None):
        super().__init__(details)
        self.status = status
        self.error = error
        self.details = details
        self.payload = payload

    def body(self):
        if self.payload is not None:
            return self.payload
        return {"error": self.error, "details": self.details}


# --------------------------------------------------------------------- SDE


REPROCESSING_SKILL_ATTR = "790"
SHIP_CATEGORY = 6
ASTEROID_CATEGORY = 25
GAS_GROUPS = {711, 4168}


def _int_or(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return default


def _float_or(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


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

        self.type_group = {}  # id -> groupID
        self.type_volume = {}  # id -> float
        self.type_portion = {}  # id -> int
        self.type_by_exact_name = {}
        self.group_category = {}
        self.group_name = {}
        self.materials = {}  # id -> [(material_id, qty)]
        self.processing_skill = {}  # id -> skill type id
        self.packaged_volumes = {}  # group name -> volume

        for row in _read_bz2_csv(os.path.join(directory, "invTypes.csv.bz2")):
            tid = int(row["typeID"])
            name = row["typeName"]
            self.types[tid] = name
            self.type_by_name.setdefault(name.lower(), tid)
            self.type_by_exact_name.setdefault(name, tid)
            self.type_group[tid] = _int_or(row.get("groupID"), 0)
            self.type_volume[tid] = _float_or(row.get("volume"), 0.0)
            self.type_portion[tid] = max(_int_or(row.get("portionSize"), 1), 1)
        for row in _read_bz2_csv(os.path.join(directory, "invGroups.csv.bz2")):
            gid = int(row["groupID"])
            self.group_category[gid] = _int_or(row.get("categoryID"), 0)
            self.group_name[gid] = row.get("groupName", "")
        for row in _read_bz2_csv(os.path.join(directory, "invTypeMaterials.csv.bz2")):
            self.materials.setdefault(int(row["typeID"]), []).append(
                (int(row["materialTypeID"]), int(row["quantity"]))
            )
        attr_path = os.path.join(directory, "dgmTypeAttributes.csv.bz2")
        if os.path.exists(attr_path):
            with bz2.open(attr_path, "rt", encoding="utf-8", newline="") as fh:
                reader = csv.reader(fh)
                header = next(reader, [])
                try:
                    i_t = header.index("typeID")
                    i_a = header.index("attributeID")
                    i_i = header.index("valueInt")
                    i_f = header.index("valueFloat")
                except ValueError:
                    reader = iter(())
                for r in reader:
                    if r[i_a] != REPROCESSING_SKILL_ATTR:
                        continue
                    v = _int_or(r[i_i], None)
                    if v is None:
                        fv = _float_or(r[i_f], None)
                        v = int(fv) if fv is not None else None
                    if v:
                        self.processing_skill[int(r[i_t])] = v
        vol_path = os.path.join(directory, "ship_volumes.yaml")
        if os.path.exists(vol_path):
            with open(vol_path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.split("#", 1)[0].strip()
                    if ":" not in line:
                        continue
                    k, v = line.rsplit(":", 1)
                    try:
                        self.packaged_volumes[k.strip().strip("'\"")] = float(v)
                    except ValueError:
                        pass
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


    def kind(self, tid):
        """Reprocessing class of a type: 'ore', 'gas' or 'scrap'."""
        gid = self.type_group.get(tid, 0)
        if gid in GAS_GROUPS:
            return "gas"
        if self.group_category.get(gid) == ASTEROID_CATEGORY:
            return "ore"
        return "scrap"

    def unit_volume(self, tid):
        gid = self.type_group.get(tid, 0)
        if self.group_category.get(gid) == SHIP_CATEGORY:
            pv = self.packaged_volumes.get(self.group_name.get(gid, ""))
            if pv is not None:
                return pv
        return self.type_volume.get(tid, 0.0)


# ------------------------------------------------------------- reprocessing

DEFAULT_EFFICIENCY = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}
STRUCTURE_MODIFIERS = {"npc_station": 0.0, "citadel": 0.0, "athanor": 0.02, "tatara": 0.055}
RIG_MODIFIERS = {None: 0.0, "t1": 1.0, "t2": 3.0}
SECURITY_MODIFIERS = {"highsec": 0.0, "lowsec": 0.06, "nullsec": 0.12}
IMPLANT_MODIFIERS = {None: 0.0, "RX-801": 0.01, "RX-802": 0.02, "RX-804": 0.04}
MARKET_NAMES = {k: k for k in MAIN_HUBS}


def _invalid(path, message):
    return ApiError(
        404,
        "INVALID_VALUE",
        message,
        payload={"code": "INVALID_VALUE", "path": path, "message": message},
    )


def _enum(value, allowed, path, default):
    if value is None:
        return default
    if not isinstance(value, str) or value not in allowed:
        opts = ", ".join(repr(a) for a in allowed if a is not None)
        raise _invalid(path, f"Invalid value {value!r} for {path}; expected one of {opts}")
    return value


def parse_config(payload):
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise _invalid("$", "Request body must be a JSON object")
    structure = payload.get("structure")
    if structure is None:
        structure = {}
    if not isinstance(structure, dict):
        raise _invalid("structure", "structure must be an object or null")
    stype = _enum(structure.get("type"), list(STRUCTURE_MODIFIERS), "structure.type", "npc_station")
    rig = structure.get("rig")
    if rig is not None:
        rig = _enum(rig, ["t1", "t2"], "structure.rig", None)
    if stype == "npc_station" and rig is not None:
        raise _invalid("structure.rig", "npc_station cannot have a rig; rig must be null")
    security = _enum(
        structure.get("security"), list(SECURITY_MODIFIERS), "structure.security", "highsec"
    )
    skills_raw = payload.get("skills")
    if skills_raw is None:
        skills_raw = {}
    if not isinstance(skills_raw, dict):
        raise _invalid("skills", "skills must be an object mapping skill names to levels")
    skills = {}
    for name, level in skills_raw.items():
        path = f"skills.{name}"
        if level is None:
            level = 0
        if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 5:
            raise _invalid(path, f"Skill level for {name!r} must be an integer 0-5")
        skills[str(name).strip().lower()] = level
    implant = _enum(payload.get("implant"), [k for k in IMPLANT_MODIFIERS if k], "implant", None)
    return {
        "type": stype,
        "rig": rig,
        "security": security,
        "skills": skills,
        "implant": implant,
    }


class ConfigYields:
    """Yield calculator derived from a stored /v1/config payload."""

    def __init__(self, sde, cfg):
        self.sde = sde
        self.cfg = cfg

    def _skill(self, name):
        return self.cfg["skills"].get(name.lower(), 0)

    def _formula(self, op):
        c = self.cfg
        rm = RIG_MODIFIERS[c["rig"]] if c["type"] != "npc_station" else 0.0
        sm = STRUCTURE_MODIFIERS[c["type"]]
        sec = SECURITY_MODIFIERS[c["security"]]
        im = IMPLANT_MODIFIERS[c["implant"]]
        r = self._skill("Reprocessing")
        re_ = self._skill("Reprocessing Efficiency")
        y = (
            (50 + rm)
            * (1 + sec)
            * (1 + sm)
            * (1 + r * 0.03)
            * (1 + re_ * 0.02)
            * (1 + op * 0.02)
            * (1 + im)
        )
        return round(round(y, 2) / 100.0, 6)

    def base(self, kind):
        if kind == "scrap":
            return round((50 + min(self._skill("Scrapmetal Processing"), 5)) / 100.0, 6)
        return self._formula(0)

    def for_type(self, tid):
        kind = self.sde.kind(tid)
        if kind == "scrap":
            return self.base("scrap")
        op = 0
        skill_id = self.sde.processing_skill.get(tid)
        if skill_id is not None and skill_id in self.sde.types:
            op = self._skill(self.sde.types[skill_id])
        return self._formula(op)


class FixedYields:
    def __init__(self, sde, eff):
        self.sde = sde
        self.eff = eff

    def base(self, kind):
        return self.eff[kind]

    def for_type(self, tid):
        return self.eff[self.sde.kind(tid)]


def _floor(x):
    import math

    return int(math.floor(x + 1e-9))


def reprocess_pool(sde, pool, yields, drill_down, used):
    """Reprocess `pool` ({type_id: qty}) once (or repeatedly when drill_down)."""
    current = dict(pool)
    for _ in range(100):
        out = {}
        changed = False
        for tid, qty in current.items():
            mats = sde.materials.get(tid)
            portion = sde.type_portion.get(tid, 1)
            portions = qty // portion if mats else 0
            if portions <= 0:
                out[tid] = out.get(tid, 0) + qty
                continue
            changed = True
            leftover = qty - portions * portion
            if leftover:
                out[tid] = out.get(tid, 0) + leftover
            y = yields.for_type(tid)
            kind = sde.kind(tid)
            used[kind] = y if kind not in used else min(used[kind], y)
            for mid, mq in mats:
                n = _floor(mq * portions * y)
                if n > 0:
                    out[mid] = out.get(mid, 0) + n
        current = out
        if not changed or not drill_down:
            break
    return current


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
        self.configs = {}  # api key -> parsed config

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

    def create_config(self, payload):
        cfg = parse_config(payload)
        key = secrets.token_hex(16)
        with self.lock:
            self.configs[key] = cfg
        return key

    def _hub_prices(self, market, type_ids):
        """{type_id: stats} at the hub station, or None when no data is loaded."""
        with self.lock:
            book = self.books.get(market)
            orders = list(book.values()) if book else None
        if not orders:
            return None
        station_id = self.sde.station_by_name.get(MAIN_HUBS[market])
        by_type = {}
        for o in orders:
            if o["type_id"] in type_ids and (
                station_id is None or o["location_id"] == station_id
            ):
                by_type.setdefault(o["type_id"], []).append(o)
        return {tid: type_stats(by_type.get(tid, [])) for tid in type_ids}

    def reprocess(self, payload, api_key):
        if api_key is not None:
            with self.lock:
                cfg = self.configs.get(api_key)
            if cfg is None:
                raise ApiError(401, "BAD_API_KEY", "", payload={"code": "BAD_API_KEY"})
        if not isinstance(payload, dict):
            raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
        items = payload.get("items")
        if not isinstance(items, dict) or not items:
            raise ApiError(400, "INVALID_FORMAT", "items must be a non-empty object")
        for name, qty in items.items():
            if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
                raise ApiError(
                    400, "INVALID_FORMAT", f"Quantity for {name!r} must be a positive integer"
                )
        eff_raw = payload.get("efficiency")
        if eff_raw is None:
            eff_raw = {}
        if not isinstance(eff_raw, dict):
            raise ApiError(400, "INVALID_FORMAT", "efficiency must be an object")
        eff = {}
        for k, d in DEFAULT_EFFICIENCY.items():
            v = eff_raw.get(k)
            if v is None:
                eff[k] = d
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                raise ApiError(400, "INVALID_FORMAT", f"efficiency.{k} must be a number 0-1")
            eff[k] = float(v)
        drill = payload.get("drill_down")
        if drill is None:
            drill = False
        if not isinstance(drill, bool):
            raise ApiError(400, "INVALID_FORMAT", "drill_down must be a boolean")
        market = payload.get("market")
        if market is not None:
            if not isinstance(market, str) or market.strip().lower() not in MAIN_HUBS:
                raise ApiError(
                    404, "UNKNOWN_MARKET", f"Unknown market {market!r}"
                )
            market = market.strip().lower()

        pool, unknown = {}, []
        for name, qty in items.items():
            tid = self.sde.type_by_exact_name.get(name)
            if tid is None and isinstance(name, str):
                tid = self.sde.type_by_name.get(name.strip().lower())
            if tid is None:
                unknown.append(name)
                continue
            pool[tid] = pool.get(tid, 0) + qty
        if unknown:
            raise ApiError(404, "UNKNOWN_ITEMS", sorted(unknown))

        yields = ConfigYields(self.sde, cfg) if api_key is not None else FixedYields(self.sde, eff)
        used = {}
        products = reprocess_pool(self.sde, pool, yields, drill, used)

        prices = None
        if market is not None:
            prices = self._hub_prices(market, set(pool) | set(products))

        def vol(tid, qty):
            return qty * self.sde.unit_volume(tid)

        def summary(entries):
            res = {"volume": round(sum(vol(t, q) for t, q in entries.items()), 2)}
            for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
                if prices is None:
                    res[k] = None
                else:
                    res[k] = round(
                        sum(q * (prices[t][k] or 0.0) for t, q in entries.items()), 2
                    )
            return res

        out_products = {}
        for tid, qty in products.items():
            entry = {"quantity": qty, "volume": round(vol(tid, qty), 2)}
            for k in ("buy", "sell"):
                p = prices[tid][k] if prices is not None else None
                entry[k] = None if p is None else round(p * qty, 2)
            out_products[self.sde.types[tid]] = entry

        return {
            "inputs": summary(pool),
            "outputs": summary(products),
            "yields": {
                k: round(used.get(k, yields.base(k)), 6) for k in ("ore", "gas", "scrap")
            },
            "products": out_products,
        }

    def compress(self, payload):
        return compress_plan(self, payload)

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


# ---------------------------------------------------------------- compress

VARIANT_LEVELS = [("base", 1.00), ("plus5", 1.05), ("plus10", 1.10), ("plus15", 1.15)]
_COMPRESSION_PREFIXES = ("batch compressed ", "compressed ")


def _strip_compression(name):
    low = name.lower()
    for p in _COMPRESSION_PREFIXES:
        if low.startswith(p):
            return low[len(p):]
    return low


def ore_variant(sde, tid):
    """Classify an ore type as 'base', 'plus5', 'plus10' or 'plus15'."""
    cache = sde.__dict__.setdefault("_variant_cache", {})
    if tid in cache:
        return cache[tid]
    gid = sde.type_group.get(tid)
    name = _strip_compression(sde.types.get(tid, ""))
    own = sum(q for _, q in sde.materials.get(tid, []))
    # The base variant is the lowest-yield sibling sharing the ore's family
    # word (e.g. "Veldspar", "Ochre") within the same inventory group.
    family = name.split()[-1] if name.split() else name
    base_total = None
    for other, g in sde.type_group.items():
        if g != gid:
            continue
        oname = _strip_compression(sde.types[other]).split()
        if not oname or oname[-1] != family:
            continue
        total = sum(q for _, q in sde.materials.get(other, []))
        if total > 0 and (base_total is None or total < base_total):
            base_total = total
    if base_total is None or own <= 0:
        variant = "base"
    else:
        ratio = own / base_total
        variant = min(VARIANT_LEVELS, key=lambda lv: abs(lv[1] - ratio))[0]
    cache[tid] = variant
    return variant


def _num(payload, key, default):
    v = payload.get(key)
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        raise ApiError(400, "INVALID_FORMAT", f"{key} must be a non-negative number")
    return float(v)


def _parse_compress(state, payload):
    sde = state.sde
    if not isinstance(payload, dict):
        raise ApiError(400, "INVALID_FORMAT", "Request body must be a JSON object")
    mats = payload.get("materials")
    if not isinstance(mats, dict) or not mats:
        raise ApiError(400, "INVALID_FORMAT", "materials must be a non-empty object")
    targets, unknown = {}, []
    for name, qty in mats.items():
        if isinstance(qty, bool) or not isinstance(qty, (int, float)) or qty < 0:
            raise ApiError(
                400, "INVALID_FORMAT", f"Quantity for {name!r} must be a non-negative integer"
            )
        tid = sde.type_by_exact_name.get(name)
        if tid is None:
            tid = sde.type_by_name.get(str(name).strip().lower())
        if tid is None:
            unknown.append(name)
            continue
        targets[tid] = targets.get(tid, 0) + int(qty)
    if unknown:
        raise ApiError(404, "UNKNOWN_ITEMS", sorted(unknown))

    hubs_raw = payload.get("hubs")
    if hubs_raw is None:
        hubs_raw = ["jita"]
    if isinstance(hubs_raw, str):
        hubs_raw = [hubs_raw]
    if not isinstance(hubs_raw, list) or not hubs_raw:
        raise ApiError(400, "INVALID_FORMAT", "hubs must be a non-empty list")
    hubs = []
    for h in hubs_raw:
        if not isinstance(h, str) or h.strip().lower() not in MAIN_HUBS:
            raise ApiError(404, "UNKNOWN_MARKET", f"Unknown hub {h!r}")
        h = h.strip().lower()
        if h not in hubs:
            hubs.append(h)

    eff_raw = payload.get("efficiencies")
    if eff_raw is None:
        eff_raw = {}
    if not isinstance(eff_raw, dict):
        raise ApiError(400, "INVALID_FORMAT", "efficiencies must be an object")
    eff = {}
    for k, d in DEFAULT_EFFICIENCY.items():
        v = eff_raw.get(k)
        if v is None:
            eff[k] = d
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
            raise ApiError(400, "INVALID_FORMAT", f"efficiencies.{k} must be a number 0-1")
        else:
            eff[k] = float(v)

    var_raw = payload.get("ore_variants")
    if var_raw is None:
        var_raw = {}
    if not isinstance(var_raw, dict):
        raise ApiError(400, "INVALID_FORMAT", "ore_variants must be an object")
    variants = {}
    for k, _ in VARIANT_LEVELS:
        v = var_raw.get(k, True)
        if v is None:
            v = True
        if not isinstance(v, bool):
            raise ApiError(400, "INVALID_FORMAT", f"ore_variants.{k} must be a boolean")
        variants[k] = v

    return {
        "targets": targets,
        "hubs": hubs,
        "cost_per_m3": _num(payload, "cost_per_m3", 0.0),
        "collateral": _num(payload, "collateral_tax", 0.0),
        "eff": eff,
        "variants": variants,
    }


def _solve_portions(cands, targets, ship_rate, coll):
    """Choose integer portion counts per candidate minimising total cost.

    cands: list of dicts with keys portion, unit_vol, orders [(price, vol, ...)]
    sorted by price, max_portions, and yield_per_portion {material: float}.
    Returns list of portion counts, or None when infeasible.
    """
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import lil_matrix

    tmats = [m for m, t in targets.items() if t > 0]
    n_c = len(cands)
    col = 0
    n_idx = []
    x_idx = []
    y_idx = {}
    for i, c in enumerate(cands):
        n_idx.append(col)
        col += 1
        x_idx.append(list(range(col, col + len(c["orders"]))))
        col += len(c["orders"])
        for m in tmats:
            if c["yield"].get(m, 0) > 0:
                y_idx[(i, m)] = col
                col += 1
    nvar = col
    cost = np.zeros(nvar)
    lb = np.zeros(nvar)
    ub = np.full(nvar, np.inf)
    integ = np.zeros(nvar)
    for i, c in enumerate(cands):
        n = n_idx[i]
        cost[n] = ship_rate * c["unit_vol"] * c["portion"]
        ub[n] = c["max_portions"]
        integ[n] = 1
        for j, o in zip(x_idx[i], c["orders"]):
            cost[j] = (1.0 + coll) * o[0]
            ub[j] = o[1]
    for (i, m), j in y_idx.items():
        integ[j] = 1

    n_rows = n_c + len(y_idx) + len(tmats)
    A = lil_matrix((n_rows, nvar))
    rlb = np.zeros(n_rows)
    rub = np.zeros(n_rows)
    r = 0
    for i, c in enumerate(cands):
        for j in x_idx[i]:
            A[r, j] = 1.0
        A[r, n_idx[i]] = -float(c["portion"])
        r += 1
    for (i, m), j in y_idx.items():
        A[r, j] = 1.0
        A[r, n_idx[i]] = -cands[i]["yield"][m]
        rlb[r], rub[r] = -np.inf, 1e-7
        r += 1
    for m in tmats:
        for (i, mm), j in y_idx.items():
            if mm == m:
                A[r, j] = 1.0
        rlb[r], rub[r] = float(targets[m]), np.inf
        r += 1

    res = milp(
        cost,
        constraints=[LinearConstraint(A.tocsr(), rlb, rub)],
        integrality=integ,
        bounds=Bounds(lb, ub),
        options={"time_limit": 40, "mip_rel_gap": 1e-9, "presolve": True},
    )
    if res.x is None:
        return None
    return [int(round(res.x[n_idx[i]])) for i in range(n_c)]


def _fill_orders(orders, qty):
    """Walk an ascending order book; returns (cost, [(order, take)])."""
    left = qty
    cost = 0.0
    takes = []
    for o in orders:
        if left <= 0:
            break
        take = min(o[1], left)
        if take > 0:
            cost += take * o[0]
            takes.append((o, take))
            left -= take
    return cost, takes


def _candidate_cost(c, portions, ship_rate, coll):
    qty = portions * c["portion"]
    items, _ = _fill_orders(c["orders"], qty)
    return items * (1.0 + coll) + qty * c["unit_vol"] * ship_rate


def _yields_of(cands, counts):
    out = {}
    for c, n in zip(cands, counts):
        if n <= 0:
            continue
        for m, a in c["yield"].items():
            v = _floor(n * a)
            if v > 0:
                out[m] = out.get(m, 0) + v
    return out


def _repair(cands, counts, targets, ship_rate, coll):
    """Make the integer solution exactly feasible and drop redundant portions."""
    counts = list(counts)
    for i, c in enumerate(cands):
        counts[i] = max(0, min(counts[i], c["max_portions"]))

    def deficit(cnts):
        y = _yields_of(cands, cnts)
        return {m: t - y.get(m, 0) for m, t in targets.items() if y.get(m, 0) < t}

    for _ in range(100000):
        d = deficit(counts)
        if not d:
            break
        best, best_score = None, None
        for i, c in enumerate(cands):
            if counts[i] >= c["max_portions"]:
                continue
            gain = sum(min(c["yield"].get(m, 0), need) for m, need in d.items())
            if gain <= 0:
                continue
            marg = _candidate_cost(c, counts[i] + 1, ship_rate, coll) - _candidate_cost(
                c, counts[i], ship_rate, coll
            )
            score = marg / gain
            if best_score is None or score < best_score:
                best, best_score = i, score
        if best is None:
            return None
        counts[best] += 1
    else:
        return None

    improved = True
    while improved:
        improved = False
        order = sorted(
            (i for i in range(len(cands)) if counts[i] > 0),
            key=lambda i: -(
                _candidate_cost(cands[i], counts[i], ship_rate, coll)
                - _candidate_cost(cands[i], counts[i] - 1, ship_rate, coll)
            ),
        )
        for i in order:
            counts[i] -= 1
            if deficit(counts):
                counts[i] += 1
            else:
                improved = True
                break
    return counts


def compress_plan(state, payload):
    sde = state.sde
    req = _parse_compress(state, payload)
    targets = req["targets"]
    hubs = req["hubs"]
    ship_rate = req["cost_per_m3"]
    coll = req["collateral"]
    eff = req["eff"]

    # Gather sell orders from the selected hub stations.
    with state.lock:
        hub_orders = {}
        for hub in hubs:
            book = state.books.get(hub)
            if book:
                hub_orders[hub] = list(book.values())
    seen = set()
    by_type = {}  # tid -> list of orders (all sides), for price stats
    for hub, orders in hub_orders.items():
        station_id = sde.station_by_name.get(MAIN_HUBS[hub])
        for o in orders:
            if station_id is not None and o["location_id"] != station_id:
                continue
            if o["order_id"] in seen:
                continue
            seen.add(o["order_id"])
            by_type.setdefault(o["type_id"], []).append(o)

    tset = {m for m, t in targets.items() if t > 0}
    cands = []
    for tid, orders in by_type.items():
        kind = sde.kind(tid)
        if kind not in ("ore", "gas"):
            continue
        mats = sde.materials.get(tid)
        if not mats or not any(m in tset for m, _ in mats):
            continue
        if kind == "ore" and not req["variants"][ore_variant(sde, tid)]:
            continue
        sells = sorted(
            (
                (o["price"], o["volume_remain"], o["location_id"], o["order_id"])
                for o in orders
                if not o["is_buy_order"] and o["volume_remain"] > 0
            ),
            key=lambda t: (t[0], t[3]),
        )
        if not sells:
            continue
        portion = sde.type_portion.get(tid, 1)
        max_portions = sum(s[1] for s in sells) // portion
        y = {}
        for m, q in mats:
            y[m] = y.get(m, 0.0) + q * eff[kind]
        cands.append(
            {
                "tid": tid,
                "kind": kind,
                "portion": portion,
                "unit_vol": sde.unit_volume(tid),
                "orders": sells,
                "max_portions": max_portions,
                "yield": y,
            }
        )

    missing = [
        sde.types[m] for m in tset if not any(c["yield"].get(m, 0) > 0 for c in cands)
    ]
    if missing:
        raise ApiError(
            404,
            "NO_CANDIDATES",
            f"No ore or gas available in {', '.join(hubs)} yields: "
            + ", ".join(sorted(missing)),
        )

    max_yield = _yields_of(cands, [c["max_portions"] for c in cands])
    short = [sde.types[m] for m in tset if max_yield.get(m, 0) < targets[m]]
    if short:
        raise ApiError(
            400,
            "INFEASIBLE",
            "Available market volume cannot satisfy targets for: " + ", ".join(sorted(short)),
        )

    cands = [c for c in cands if c["max_portions"] > 0]
    counts = _solve_portions(cands, targets, ship_rate, coll) if tset else [0] * len(cands)
    if counts is None:
        raise ApiError(400, "INFEASIBLE", "No combination of purchases meets the targets")
    counts = _repair(cands, counts, targets, ship_rate, coll)
    if counts is None:
        raise ApiError(400, "INFEASIBLE", "No combination of purchases meets the targets")

    # Build the response.
    buy_list = {}
    items_total = 0.0
    volume_total = 0.0
    for c, n in zip(cands, counts):
        if n <= 0:
            continue
        qty = n * c["portion"]
        cost, takes = _fill_orders(c["orders"], qty)
        per_station = {}
        for o, take in takes:
            ent = per_station.setdefault(o[2], [0, 0.0])
            ent[0] += take
            ent[1] += take * o[0]
        purchases = {}
        for lid, (q, tot) in per_station.items():
            purchases[state.station_name(lid)] = {
                "quantity": q,
                "total": round(tot, 2),
                "avg_price": round(tot / q, 2) if q else 0.0,
            }
        vol = qty * c["unit_vol"]
        items_total += cost
        volume_total += vol
        buy_list[sde.types[c["tid"]]] = {
            "quantity": qty,
            "cost": round(cost, 2),
            "volume": round(vol, 6),
            "category": c["kind"],
            "purchases": purchases,
        }

    actual = _yields_of(cands, counts)
    price_types = set(actual) | set(targets)
    stats = {m: type_stats(by_type.get(m, [])) for m in price_types}

    def p5(m, k):
        return stats[m][k] or 0.0

    yields = {}
    excess_value = 0.0
    for m in list(targets) + [m for m in actual if m not in targets]:
        a = actual.get(m, 0)
        tgt = targets.get(m)
        yields[sde.types[m]] = {
            "target": tgt,
            "actual": a,
            "buy": round(a * p5(m, "buy_5pct"), 2),
            "sell": round(a * p5(m, "sell_5pct"), 2),
        }
        excess_value += max(a - (tgt or 0), 0) * p5(m, "sell_5pct")

    shipping = volume_total * ship_rate
    collateral = items_total * coll
    return {
        "buy_list": buy_list,
        "total": round(items_total + shipping + collateral, 2),
        "shipping": round(shipping, 2),
        "collateral_tax": round(collateral, 2),
        "items": round(items_total, 2),
        "raw_ship": round(
            sum(t * sde.unit_volume(m) for m, t in targets.items()) * ship_rate, 2
        ),
        "material_value": round(
            sum(t * p5(m, "sell_5pct") for m, t in targets.items()), 2
        ),
        "excess_value": round(excess_value, 2),
        "yields": yields,
    }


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

        @staticmethod
        def _json(body):
            if not body or not body.strip():
                return {}
            try:
                return json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as e:
                raise ApiError(400, "INVALID_FORMAT", f"Invalid JSON body: {e}")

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
                self._send(e.status, e.body())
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
            if method == "POST" and res == "config" and len(parts) == 2:
                payload = self._json(body)
                return 201, {"key": state.create_config(payload)}
            if method == "POST" and res == "reprocess" and len(parts) == 2:
                payload = self._json(body)
                key = self.headers.get("X-API-Key")
                return 201, state.reprocess(payload, key)
            if method == "POST" and res == "compress" and len(parts) == 2:
                payload = self._json(body)
                return 200, state.compress(payload)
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
