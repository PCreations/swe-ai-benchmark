"""Hauling route planner for New Eden using the EVE Static Data Export."""
import argparse
import bz2
import csv
import heapq
import json
import math
import os
import sys

import yamlmini

AU_IN_M = 149_597_870_700
ZARZAKH = "Zarzakh"
ZARZAKH_LOCK_SECONDS = 6 * 3600
STARGATE_GROUP_ID = "10"


# --------------------------------------------------------------------------- data

def _read_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


class Universe:
    def __init__(self, sde_dir):
        self.system_name = {}
        self.system_sec = {}
        self.system_id = {}
        for r in _read_csv(sde_dir, "mapSolarSystems.csv.bz2"):
            sid = int(r["solarSystemID"])
            self.system_name[sid] = r["solarSystemName"]
            self.system_sec[sid] = float(r["security"])
            self.system_id[r["solarSystemName"]] = sid

        self.adj = {}
        for r in _read_csv(sde_dir, "mapSolarSystemJumps.csv.bz2"):
            a, b = int(r["fromSolarSystemID"]), int(r["toSolarSystemID"])
            self.adj.setdefault(a, set()).add(b)
            self.adj.setdefault(b, set()).add(a)

        self.stations = {}  # name -> (system id, position)
        for r in _read_csv(sde_dir, "staStations.csv.bz2"):
            self.stations[r["stationName"]] = (
                int(r["solarSystemID"]),
                (float(r["x"]), float(r["y"]), float(r["z"])),
            )

        # (system id, destination system id) -> gate position
        self.gates = {}
        for r in _read_csv(sde_dir, "mapDenormalize.csv.bz2"):
            if r["groupID"] != STARGATE_GROUP_ID:
                continue
            name = r["itemName"]
            if "(" not in name:
                continue
            dest_name = name[name.index("(") + 1:name.rindex(")")]
            dest = self.system_id.get(dest_name)
            if dest is None:
                continue
            self.gates[(int(r["solarSystemID"]), dest)] = (
                float(r["x"]), float(r["y"]), float(r["z"]))

        # Only keep connections that have gates on both sides.
        for a in list(self.adj):
            self.adj[a] = {b for b in self.adj[a]
                           if (a, b) in self.gates and (b, a) in self.gates}

    def resolve(self, name):
        """Return ('station'|'system', system id, position or None)."""
        if name in self.stations:
            sid, pos = self.stations[name]
            return "station", sid, pos
        if name in self.system_id:
            return "system", self.system_id[name], None
        low = name.lower()
        for st, (sid, pos) in self.stations.items():
            if st.lower() == low:
                return "station", sid, pos
        for sn, sid in self.system_id.items():
            if sn.lower() == low:
                return "system", sid, None
        return None

    def canonical_station(self, name):
        if name in self.stations:
            return name
        low = name.lower()
        for st in self.stations:
            if st.lower() == low:
                return st
        return name


# --------------------------------------------------------------------------- physics

def warp_time(distance, warp_speed_au, top_speed):
    """Time in seconds to warp `distance` meters."""
    if distance <= 0:
        return 0.0
    v_drop = min(top_speed / 2.0, 100.0)
    if v_drop <= 0:
        v_drop = 1.0  # guard against a zero dropout speed (ln undefined)
    k_a = warp_speed_au
    k_d = min(warp_speed_au / 3.0, 2.0)
    v_warp = warp_speed_au * AU_IN_M
    d_a = AU_IN_M
    d_d = v_warp / k_d
    d_min = d_a + d_d
    if distance < d_min:
        v_warp = distance * k_a * k_d / (k_a + k_d)
        t_cruise = 0.0
    else:
        t_cruise = (distance - d_min) / v_warp
    t_accel = math.log(v_warp / k_a) / k_a
    t_decel = math.log(v_warp / v_drop) / k_d
    return t_accel + t_cruise + t_decel


# --------------------------------------------------------------------------- planner

def plan(uni, start, end, align, top_speed, warp_speed, dock_time, gate_time,
         allowed=None):
    """Fastest route. `allowed` optionally restricts which systems may be entered."""
    align_t = math.ceil(align)
    zar = uni.system_id.get(ZARZAKH)

    def travel(p, q):
        d = math.dist(p, q)
        if d <= 0:
            return 0.0
        return align_t + warp_time(d, warp_speed, top_speed)

    s_kind, s_sys, s_pos = start
    e_kind, e_sys, e_pos = end

    if s_kind == "station":
        pos, docked = s_pos, True
    else:
        neigh = uni.adj.get(s_sys, set())
        if neigh:
            first = min(neigh, key=lambda x: uni.system_name[x])
            pos = uni.gates[(s_sys, first)]
        else:
            pos = (0.0, 0.0, 0.0)
        docked = False

    # Trivial: already at the destination.
    if e_kind == "system" and s_sys == e_sys:
        return 0.0, [s_sys]
    if e_kind == "station" and s_kind == "station" and s_pos == e_pos and s_sys == e_sys:
        return 0.0, [s_sys]

    # state: (time, counter, system, position, docked, lock_gate_dest, lock_time, path)
    counter = 0
    pq = [(0.0, counter, s_sys, pos, docked, None, 0.0, (s_sys,))]
    seen = set()
    while pq:
        t, _, sy, p, dk, lock, lock_t, path = heapq.heappop(pq)
        key = (sy, p, dk, lock if sy == zar else None)
        if key in seen:
            continue
        seen.add(key)

        if sy == e_sys:
            if e_kind == "system" and len(path) > 1:
                return t, list(path)
            if e_kind == "station" and dk and p == e_pos:
                return t, list(path)

        ready = t + (dock_time if dk else 0.0)

        if e_kind == "station" and sy == e_sys and not (dk and p == e_pos):
            tt = ready + travel(p, e_pos) + dock_time
            counter += 1
            heapq.heappush(pq, (tt, counter, sy, e_pos, True, lock, lock_t, path))

        for n in uni.adj.get(sy, ()):
            if allowed is not None and n not in allowed:
                continue
            g = uni.gates[(sy, n)]
            if not dk and g == p:
                tt = t
            else:
                tt = ready + travel(p, g)
            if sy == zar and lock is not None and n != lock:
                tt = max(tt, lock_t + ZARZAKH_LOCK_SECONDS)
            tt += gate_time
            if n == zar:
                n_lock, n_lock_t = sy, tt
            else:
                n_lock, n_lock_t = lock, lock_t
            counter += 1
            heapq.heappush(pq, (tt, counter, n, uni.gates[(n, sy)], False,
                                n_lock, n_lock_t, path + (n,)))
    return None


def fmt_time(seconds):
    minutes = math.ceil(round(seconds, 6) / 60.0)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


# --------------------------------------------------------------------------- hauling

HIGHSEC_MIN = 0.45
FREIGHTER = "freighter"
SHIP_TYPES = ("deep space transport", "blockade runner", "freighter")


class InputError(Exception):
    pass


def fmt_m3(v):
    return f"{v:,.2f} m3"


def _num(d, key, where, minimum=None, strict=False, default=None):
    if not isinstance(d, dict) or key not in d or d[key] is None:
        if default is not None:
            return default
        raise InputError(f"missing '{key}' in {where}")
    v = d[key]
    if isinstance(v, bool):
        raise InputError(f"'{key}' in {where} must be a number")
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise InputError(f"'{key}' in {where} must be a number")
    if not math.isfinite(v):
        raise InputError(f"'{key}' in {where} must be finite")
    if minimum is not None and (v <= minimum if strict else v < minimum):
        raise InputError(f"'{key}' in {where} must be {'>' if strict else '>='} {minimum}")
    return v


def read_config(path):
    try:
        cfg = yamlmini.load_file(path)
    except OSError as e:
        raise InputError(f"cannot read config: {e}")
    except ValueError as e:
        raise InputError(f"invalid config: {e}")
    if not isinstance(cfg, dict):
        raise InputError("config must be a mapping")
    ships = cfg.get("ships")
    if not isinstance(ships, dict):
        raise InputError("config has no 'ships' mapping")
    return cfg


def load_config(path, ship_name):
    cfg = read_config(path)
    ships = cfg["ships"]
    ship = ships.get(ship_name)
    if ship is None:
        low = ship_name.lower()
        for k, v in ships.items():
            if str(k).lower() == low:
                ship = v
                break
    if not isinstance(ship, dict):
        raise InputError(f"unknown ship: {ship_name}")
    return parse_ship(cfg, ship_name, ship)


DEFAULT_EHP = {"deep space transport": 60_000.0, "freighter": 300_000.0}


def parse_ship(cfg, ship_name, ship):
    if not isinstance(ship, dict):
        raise InputError(f"invalid ship: {ship_name}")
    where = f"ship '{ship_name}'"
    stype = str(ship.get("type") or "").strip()
    if stype.lower() not in SHIP_TYPES:
        raise InputError(f"invalid ship type '{stype}' for {where}")
    times = cfg.get("times")
    if not isinstance(times, dict):
        raise InputError("config has no 'times' mapping")
    return {
        "name": str(ship_name),
        "ehp": _num(ship, "ehp", where, 0, default=DEFAULT_EHP.get(stype.lower(), 0.0)),
        "type": stype.lower(),
        "align": _num(ship, "align", where, 0, strict=True),
        "top_speed": _num(ship, "top_speed", where, 0),
        "warp_speed": _num(ship, "warp_speed", where, 0, strict=True),
        "cargo_size": _num(ship, "cargo_size", where, 0),
        "dock": _num(times, "dock", "times", 0, strict=True),
        "gate": _num(times, "gate", "times", 0, strict=True),
        "move_cargo": _num(times, "move_cargo", "times", 0, strict=True),
    }


def load_manifest(path):
    if path is None:
        return 0.0, []
    try:
        man = yamlmini.load_file(path)
    except OSError as e:
        raise InputError(f"cannot read manifest: {e}")
    except ValueError as e:
        raise InputError(f"invalid manifest: {e}")
    if man is None:
        return 0.0, []
    if not isinstance(man, dict):
        raise InputError("manifest must be a mapping")
    start_cargo = _num(man, "start_cargo", "manifest", 0, default=0.0)
    wps = man.get("waypoints") or []
    if not isinstance(wps, list):
        raise InputError("manifest 'waypoints' must be a list")
    out = []
    for i, wp in enumerate(wps):
        if isinstance(wp, str):
            wp = {"name": wp}
        if not isinstance(wp, dict) or not wp.get("name"):
            raise InputError(f"waypoint {i + 1} has no name")
        cargo = _num(wp, "cargo", f"waypoint {i + 1}", 0, default=0.0)
        out.append((str(wp["name"]), cargo))
    return start_cargo, out


class Hauler:
    def __init__(self, uni, ship):
        self.uni = uni
        self.ship = ship
        self.cache = {}
        self.highsec = None
        if ship["type"] == FREIGHTER:
            self.highsec = {s for s, v in uni.system_sec.items() if v >= HIGHSEC_MIN}

    def leg(self, a, b):
        key = (a, b)
        if key not in self.cache:
            sh = self.ship
            args = (self.uni, a, b, sh["align"], sh["top_speed"], sh["warp_speed"],
                    sh["dock"], sh["gate"])
            res = None
            if self.highsec is not None:
                res = plan(*args, allowed=self.highsec)
            if res is None:
                res = plan(*args)
            if res is None:
                raise InputError("no route found")
            self.cache[key] = res
        return self.cache[key]


EPS = 1e-9
TIME_TOL = 1e-6
MAX_PARTITION_ITEMS = 10


def _set_partitions(items, cap, amounts, max_groups):
    """Yield partitions of `items` into at most `max_groups` groups whose
    total amount fits `cap`."""
    if not items:
        yield []
        return
    first, rest = items[0], items[1:]
    for part in _set_partitions(rest, cap, amounts, max_groups):
        for i, grp in enumerate(part):
            if sum(amounts[j] for j in grp) + amounts[first] <= cap + EPS:
                yield part[:i] + [[first] + grp] + part[i + 1:]
        if len(part) < max_groups:
            yield [[first]] + part


def haul(uni, ship, start_name, end_name, start_cargo, waypoints):
    """Return (output lines, total seconds, moved m3)."""
    def resolve(name, what):
        loc = uni.resolve(name)
        if loc is None:
            raise InputError(f"unknown {what} location: {name}")
        label = uni.canonical_station(name) if loc[0] == "station" else uni.system_name[loc[1]]
        return (label, loc)

    start = resolve(start_name, "start")
    end = resolve(end_name, "end")
    stops = [start] + [resolve(n, "waypoint") for n, _ in waypoints]
    cargo = [start_cargo] + [c for _, c in waypoints]
    cap = ship["cargo_size"]
    if sum(cargo) > EPS and cap <= EPS:
        raise InputError("ship has no cargo capacity")

    hauler = Hauler(uni, ship)
    # Waypoints without cargo are pure stops, visited on the first trip.
    pure = [i for i in range(1, len(stops)) if cargo[i] <= EPS]

    # ---------------------------------------------------------- simulation
    def run_trip(origin, trip, out=None):
        """Fly one trip from `origin`; return (seconds, hold, warps w/ cargo)."""
        here = origin
        t = 0.0
        hold = 0.0
        cargo_warps = 0
        seq = list(trip) + [(None, 0.0)]
        for idx, amount in seq:
            dest = end if idx is None else stops[idx]
            if here[1] != dest[1]:
                lt, path = hauler.leg(here[1], dest[1])
                t += lt
                if hold > EPS:
                    cargo_warps += len(path)
                if out is not None:
                    if here[1][0] == "station":
                        out.append("UNDOCK")
                    if len(path) > 1:
                        out.append("GO: " + " -> ".join(
                            f"{uni.system_name[s]} ({uni.system_sec[s]:.1f})" for s in path))
                    if dest[1][0] == "station":
                        out.append(f"DOCK: {dest[0]}")
                here = dest
            if idx is not None and amount > EPS:
                if out is not None:
                    out.append(f"LOAD: {fmt_m3(amount)}")
                t += ship["move_cargo"]
                hold += amount
        if hold > EPS:
            if out is not None:
                out.append(f"UNLOAD: {fmt_m3(hold)}")
            t += ship["move_cargo"]
        return t, hold, cargo_warps

    cost_cache = {}

    def trip_cost(origin_is_start, trip):
        key = (origin_is_start, tuple(trip))
        if key not in cost_cache:
            cost_cache[key] = run_trip(start if origin_is_start else end, trip)
        return cost_cache[key]

    def with_pure(trip):
        return sorted(list(trip) + [(i, 0.0) for i in pure], key=lambda x: x[0])

    def order_trips(trips, finished):
        """Pick the trip order minimising time, then apply tie-breaks."""
        if not trips:
            return [with_pure([])], trip_cost(True, with_pure([]))[0]

        def tiebreak(k, first):
            tr = with_pure(trips[k]) if first else trips[k]
            names = [stops[i][0] for i, _ in tr]
            return (-finished[k], trip_cost(first, tr)[2], names)

        from_end = [trip_cost(False, tr)[0] for tr in trips]
        base = sum(from_end)
        totals = [base - from_end[k] + trip_cost(True, with_pure(trips[k]))[0]
                  for k in range(len(trips))]
        best = min(totals)
        cands = [k for k in range(len(trips)) if totals[k] <= best + TIME_TOL]
        first = min(cands, key=lambda k: tiebreak(k, True))
        rest = sorted((k for k in range(len(trips)) if k != first),
                      key=lambda k: tiebreak(k, False))
        ordered = [with_pure(trips[first])] + [trips[k] for k in rest]
        total = sum(trip_cost(i == 0, tr)[0] for i, tr in enumerate(ordered))
        return ordered, total

    # ------------------------------------------------- plan A: whole waypoints
    # Cargo larger than the hold goes out in full-hold trips; the remainders
    # are packed into trips without splitting them further.
    plans = []
    full_trips, rem = [], {}
    for i, c in enumerate(cargo):
        if c <= EPS:
            continue
        n_full = int(math.floor(c / cap + EPS)) if cap > EPS else 0
        r = c - n_full * cap
        if r <= EPS * max(1.0, c):
            r = 0.0
        full_trips += [[(i, cap)] for _ in range(n_full)]
        if r > 0:
            rem[i] = r
    items = sorted(rem)
    if len(items) <= MAX_PARTITION_ITEMS:
        best = None
        # Fewer trips is (nearly) always faster: allow at most one trip more
        # than the minimum the remainders need.
        max_groups = int(math.ceil(sum(rem.values()) / cap - EPS)) + 1 if rem else 0
        for part in _set_partitions(items, cap, rem, max_groups):
            trips = [sorted((i, rem[i]) for i in grp) for grp in part] + full_trips
            # A waypoint is finished by the trip that loads its remainder (or
            # its single full-hold load).
            finished = []
            for k, tr in enumerate(trips):
                f = 0
                for i, a in tr:
                    if i == 0:
                        continue
                    if k < len(trips) - len(full_trips):
                        f += 1
                    elif i not in rem and cargo[i] <= cap + EPS:
                        f += 1
                finished.append(f)
            ordered, total = order_trips(trips, finished)
            if best is None or total < best[0] - TIME_TOL or (
                    abs(total - best[0]) <= TIME_TOL and len(ordered) < best[1]):
                best = (total, len(ordered), ordered)
        if best is not None:
            plans.append((best[0], 0, best[2]))

    # ------------------------------------------- plan B: greedy hold filling
    remaining = list(cargo)
    trips = []
    while sum(remaining) > EPS:
        left = cap
        tr = []
        for i in list(range(1, len(remaining))) + [0]:  # waypoints first, then start
            take = min(remaining[i], left)
            if take > EPS:
                tr.append((i, take))
                left -= take
                remaining[i] -= take
                if remaining[i] < EPS:
                    remaining[i] = 0.0
        trips.append(sorted(tr))
    if not trips:
        trips = [[]]
    ordered = [with_pure(trips[0])] + trips[1:]
    total = sum(trip_cost(i == 0, tr)[0] for i, tr in enumerate(ordered))
    plans.append((total, 1, ordered))

    best_total = min(p[0] for p in plans)
    chosen = min((p for p in plans if p[0] <= best_total + TIME_TOL),
                 key=lambda p: p[1])[2]

    out = [f"START: {start[0]}"]
    total = 0.0
    moved = 0.0
    for n, tr in enumerate(chosen):
        if n > 0:
            out.append(f"[--- TRIP {n + 1} ---]")
        t, hold, _ = run_trip(start if n == 0 else end, tr, out)
        total += t
        moved += hold
    return out, total, moved


# --------------------------------------------------------------------------- contracts

BLOCKADE_RUNNER = "blockade runner"


def bankers(value, places=2):
    """Round half to even on the decimal representation of `value`."""
    from decimal import Decimal, ROUND_HALF_EVEN
    q = Decimal(1).scaleb(-places)
    return Decimal(repr(float(value))).quantize(q, rounding=ROUND_HALF_EVEN)


def fmt_isk_m(isk):
    return f"{bankers(isk / 1e6)}M"


def load_contracts(path, uni):
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as e:
        raise InputError(f"cannot read contracts: {e}")
    out = []
    for n, line in enumerate(raw.splitlines()):
        if not line.strip():
            continue
        try:
            c = json.loads(line)
        except ValueError as e:
            raise InputError(f"invalid contract on line {n + 1}: {e}")
        if not isinstance(c, dict):
            raise InputError(f"invalid contract on line {n + 1}")
        cid = len(out) + 1
        where = f"contract {cid}"
        locs = []
        for key in ("start", "end"):
            name = c.get(key)
            if not isinstance(name, str) or not name:
                raise InputError(f"missing '{key}' in {where}")
            loc = uni.resolve(name)
            if loc is None:
                raise InputError(f"unknown {key} location in {where}: {name}")
            locs.append(loc)
        reward = _num(c, "reward", where, 0, default=0.0)
        collateral = _num(c, "collateral", where, 0, default=0.0)
        value = _num(c, "actual_value", where, 0, default=collateral)
        out.append({
            "id": cid,
            "start": locs[0],
            "end": locs[1],
            "m3": _num(c, "m3", where, 0, default=0.0),
            "reward": reward,
            "collateral": collateral,
            "value": value,
            "issuer": str(c.get("issuer") or ""),
        })
    return out


class ContractPlanner:
    def __init__(self, uni, ship, base, contracts, min_isk_per_jump, max_isk_per_ehp,
                 max_time):
        self.uni = uni
        self.ship = ship
        self.base = base
        self.hauler = Hauler(uni, ship)
        self.by_id = {c["id"]: c for c in contracts}
        self.min_ipj = min_isk_per_jump
        self.max_value = None
        if max_isk_per_ehp is not None and ship["type"] != BLOCKADE_RUNNER:
            self.max_value = ship["ehp"] * max_isk_per_ehp
        self.max_time = max_time * 60.0 if max_time is not None else None
        self.contracts = [c for c in contracts if self.eligible(c)]

    def eligible(self, c):
        if c["m3"] > self.ship["cargo_size"] + EPS:
            return False
        if self.max_value is not None and c["value"] > self.max_value + EPS:
            return False
        if c["start"] == c["end"]:
            return False
        return True

    def leg(self, a, b):
        try:
            return self.hauler.leg(a, b)
        except InputError:
            return None

    def loc(self, ev):
        kind, cid = ev
        return self.by_id[cid]["start" if kind == "P" else "end"]

    def groups(self, events):
        """Group consecutive events at the same location; unloads first."""
        out = []
        for ev in events:
            loc = self.loc(ev)
            if out and out[-1][0] == loc:
                out[-1][1].append(ev)
            else:
                out.append((loc, [ev]))

        def key(ev):
            c = self.by_id[ev[1]]
            return (0 if ev[0] == "D" else 1, c["issuer"], c["id"])
        return [(loc, sorted(evs, key=key)) for loc, evs in out]

    def evaluate(self, events):
        """Return (total s, hauling s, jumps) or None if infeasible."""
        cap = self.ship["cargo_size"]
        here = self.base
        t = 0.0
        jumps = 0
        hold = 0.0
        value = 0.0
        for loc, evs in self.groups(events):
            if loc != here:
                res = self.leg(here, loc)
                if res is None:
                    return None
                t += res[0]
                jumps += len(res[1]) - 1
                here = loc
            for kind, cid in evs:
                c = self.by_id[cid]
                sign = 1 if kind == "P" else -1
                hold += sign * c["m3"]
                value += sign * c["value"]
                t += self.ship["move_cargo"]
                if hold > cap + EPS:
                    return None
                if self.max_value is not None and value > self.max_value + EPS:
                    return None
        haul_t = t
        if here != self.base:
            res = self.leg(here, self.base)
            if res is None:
                return None
            t += res[0]
            jumps += len(res[1]) - 1
        return t, haul_t, jumps

    def build(self):
        events = []
        cur = self.evaluate(events)
        order = sorted(self.contracts, key=lambda c: (-c["reward"], c["issuer"], c["id"]))
        for c in order:
            best = None
            n = len(events)
            for i in range(n + 1):
                for j in range(i, n + 1):
                    cand = events[:i] + [("P", c["id"])] + events[i:j] + \
                        [("D", c["id"])] + events[j:]
                    res = self.evaluate(cand)
                    if res is None:
                        continue
                    if self.max_time is not None and res[1] > self.max_time + TIME_TOL:
                        continue
                    k = (res[0], res[2])
                    if best is None or k < best[0]:
                        best = (k, cand, res)
            if best is None:
                continue
            added_jumps = best[2][2] - cur[2]
            if self.min_ipj is not None and added_jumps > 0 and \
                    c["reward"] / added_jumps < self.min_ipj - EPS:
                continue
            events, cur = best[1], best[2]
        return events, cur

    def render(self, events):
        uni = self.uni

        def label(loc):
            kind, sid, pos = loc
            if kind == "station":
                for name, (s, p) in uni.stations.items():
                    if s == sid and p == pos:
                        return name
            return uni.system_name[sid]

        out = [f"START: {self.base_label}"]
        here = self.base
        held_since = {}
        jumps = 0

        def move(dest):
            nonlocal here, jumps
            if dest == here:
                return
            _, path = self.leg(here, dest)
            if here[0] == "station":
                out.append("UNDOCK")
            if len(path) > 1:
                out.append("GO: " + " -> ".join(
                    f"{uni.system_name[s]} ({uni.system_sec[s]:.1f})" for s in path))
            if dest[0] == "station":
                out.append(f"DOCK: {label(dest)}")
            jumps += len(path) - 1
            here = dest

        moved = 0.0
        for loc, evs in self.groups(events):
            move(loc)
            for kind, cid in evs:
                c = self.by_id[cid]
                if kind == "P":
                    held_since[cid] = jumps
                    out.append(f"LOAD {c['issuer']} (id={cid}): {fmt_isk_m(c['reward'])} ISK"
                               f" | {fmt_m3(c['m3'])}")
                else:
                    out.append(f"UNLOAD {c['issuer']} (id={cid}): "
                               f"{jumps - held_since[cid]} Jumps | {fmt_m3(c['m3'])}")
                    moved += c["m3"]
        move(self.base)
        return out, moved


def contracts_main(args):
    try:
        cfg = read_config(args.config)
        times = cfg.get("times")
        if not isinstance(times, dict):
            raise InputError("config has no 'times' mapping")
        ships = [parse_ship(cfg, name, s) for name, s in cfg["ships"].items()]
        if not ships:
            raise InputError("config has no ships")
        min_ipj = cfg.get("min_isk_per_jump")
        min_ipj = None if min_ipj is None else _num(cfg, "min_isk_per_jump", "config", 0)
        max_ipe = cfg.get("max_isk_per_ehp")
        max_ipe = None if max_ipe is None else _num(cfg, "max_isk_per_ehp", "config", 0)
        if not os.path.isdir(args.sde):
            raise InputError(f"SDE directory not found: {args.sde}")
        uni = Universe(args.sde)
        base = uni.resolve(args.start)
        if base is None:
            raise InputError(f"unknown start location: {args.start}")
        base_label = uni.canonical_station(args.start) if base[0] == "station" \
            else uni.system_name[base[1]]
        contracts = load_contracts(args.contracts, uni)

        best = None
        for ship in ships:
            pl = ContractPlanner(uni, ship, base, contracts, min_ipj, max_ipe, args.max_time)
            pl.base_label = base_label
            events, res = pl.build()
            if not events:
                continue
            profit = sum(pl.by_id[cid]["reward"] for k, cid in events if k == "P")
            key = (-profit, round(res[0], 6), -ship["ehp"], ship["name"])
            if best is None or key < best[0]:
                best = (key, pl, events, res, profit)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if best is None:
        print("No Good Contracts")
        return 0
    _, pl, events, (total, _, jumps), profit = best
    out, moved = pl.render(events)
    n = sum(1 for k, _ in events if k == "P")
    out.insert(0, f"SHIP: {pl.ship['name']}")
    out.append(f"DONE: {fmt_time(total)}")
    out.append(f"MOVED: {fmt_m3(moved)}")
    out.append(f"NUM CONTRACTS: {n}")
    out.append(f"PROFIT: {fmt_isk_m(profit)}")
    out.append(f"ISK/M3: {bankers(profit / moved) if moved > EPS else bankers(0)}")
    out.append(f"ISK/Jump: {fmt_isk_m(profit / jumps if jumps else profit)}")
    hours = total / 3600.0
    out.append(f"ISK/Hour: {fmt_isk_m(profit / hours if hours > 0 else 0.0)}")
    print("\n".join(out))
    return 0


# --------------------------------------------------------------------------- CLI

def _positive(name, allow_zero=False):
    def conv(s):
        try:
            v = float(s)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number")
        if not math.isfinite(v) or (v < 0 if allow_zero else v <= 0):
            raise argparse.ArgumentTypeError(
                f"{name} must be {'>= 0' if allow_zero else '> 0'}")
        return v
    return conv


def main(argv=None):
    root = argparse.ArgumentParser(description="Hauling planner for New Eden.")
    sub = root.add_subparsers(dest="command", required=True)

    cp = sub.add_parser("contracts", help="Plan the most profitable contract run.")
    cp.add_argument("start")
    cp.add_argument("contracts")
    cp.add_argument("--config", required=True)
    cp.add_argument("--sde", required=True)
    cp.add_argument("--target-iph", type=_positive("--target-iph", allow_zero=True))
    cp.add_argument("--max-time", type=int)

    ap = sub.add_parser("plan", help="Plan a hauling route.")
    ap.add_argument("start")
    ap.add_argument("end")
    ap.add_argument("--align", type=_positive("--align"))
    ap.add_argument("--top-speed", type=_positive("--top-speed", allow_zero=True))
    ap.add_argument("--warp-speed", type=_positive("--warp-speed"))
    ap.add_argument("--dock-time", type=_positive("--dock-time"))
    ap.add_argument("--gate-time", type=_positive("--gate-time"))
    ap.add_argument("--sde", required=True)
    ap.add_argument("--manifest")
    ap.add_argument("--config")
    ap.add_argument("--ship")
    args = root.parse_args(argv)
    if args.command == "contracts":
        if args.max_time is not None and args.max_time < 0:
            cp.error("--max-time must be >= 0")
        return contracts_main(args)

    if args.config is not None or args.ship is not None or args.manifest is not None:
        if args.config is None or args.ship is None:
            ap.error("--config and --ship are required in hauling mode")
        return hauling_main(args)
    missing = [f for f in ("align", "top_speed", "warp_speed", "dock_time", "gate_time")
               if getattr(args, f) is None]
    if missing:
        ap.error("missing required arguments: " + ", ".join(
            "--" + m.replace("_", "-") for m in missing))

    if not os.path.isdir(args.sde):
        print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 1
    uni = Universe(args.sde)

    start = uni.resolve(args.start)
    if start is None:
        print(f"error: unknown start location: {args.start}", file=sys.stderr)
        return 1
    end = uni.resolve(args.end)
    if end is None:
        print(f"error: unknown end location: {args.end}", file=sys.stderr)
        return 1

    result = plan(uni, start, end, args.align, args.top_speed, args.warp_speed,
                  args.dock_time, args.gate_time)
    if result is None:
        print("error: no route found", file=sys.stderr)
        return 1
    total, path = result

    start_label = uni.canonical_station(args.start) if start[0] == "station" \
        else uni.system_name[start[1]]
    out = [f"START: {start_label}"]
    if start[0] == "station":
        out.append("UNDOCK")
    if len(path) > 1:
        out.append("GO: " + " -> ".join(
            f"{uni.system_name[s]} ({uni.system_sec[s]:.1f})" for s in path))
    if end[0] == "station":
        out.append(f"DOCK: {uni.canonical_station(args.end)}")
    out.append(f"DONE: {fmt_time(total)}")
    print("\n".join(out))
    return 0


def hauling_main(args):
    try:
        ship = load_config(args.config, args.ship)
        start_cargo, waypoints = load_manifest(args.manifest)
        if not os.path.isdir(args.sde):
            raise InputError(f"SDE directory not found: {args.sde}")
        uni = Universe(args.sde)
        out, total, moved = haul(uni, ship, args.start, args.end, start_cargo, waypoints)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    out.append(f"DONE: {fmt_time(total)}")
    if moved > 1e-9:
        out.append(f"MOVED: {fmt_m3(moved)}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
