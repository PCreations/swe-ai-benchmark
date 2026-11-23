#!/usr/bin/env python3
"""EVE Online hauling route planner using the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import heapq
import math
import os
import sys

AU_IN_M = 149_597_870_700.0
ZARZAKH_LOCK_SECONDS = 6 * 3600.0


def _open_csv(sde_dir, name):
    path = os.path.join(sde_dir, name + ".csv.bz2")
    if os.path.exists(path):
        return bz2.open(path, "rt", encoding="utf-8", newline="")
    return open(os.path.join(sde_dir, name + ".csv"), "r", encoding="utf-8", newline="")


class Universe:
    def __init__(self, sde_dir):
        self.systems = {}
        self.system_by_name = {}
        self.system_by_lower = {}
        self.adj = {}
        self.gates = {}
        self.stations = {}
        self.station_by_name = {}
        self.station_by_lower = {}
        self._load(sde_dir)

    def _load(self, sde_dir):
        with _open_csv(sde_dir, "mapSolarSystems") as f:
            for row in csv.DictReader(f):
                sid = int(row["solarSystemID"])
                name = row["solarSystemName"]
                self.systems[sid] = {"name": name, "security": float(row["security"])}
                self.system_by_name[name] = sid
                self.system_by_lower.setdefault(name.lower(), sid)
                self.adj.setdefault(sid, set())
        with _open_csv(sde_dir, "mapSolarSystemJumps") as f:
            for row in csv.DictReader(f):
                a = int(row["fromSolarSystemID"])
                b = int(row["toSolarSystemID"])
                if a in self.systems and b in self.systems and a != b:
                    self.adj[a].add(b)
                    self.adj[b].add(a)
        with _open_csv(sde_dir, "mapDenormalize") as f:
            for row in csv.DictReader(f):
                if row["groupID"] != "10":
                    continue
                name = row["itemName"]
                if not (name.startswith("Stargate (") and name.endswith(")")):
                    continue
                dest = self.system_by_name.get(name[len("Stargate ("):-1])
                try:
                    src = int(row["solarSystemID"])
                except ValueError:
                    continue
                if dest is None:
                    continue
                self.gates[(src, dest)] = (float(row["x"]), float(row["y"]), float(row["z"]))
        with _open_csv(sde_dir, "staStations") as f:
            for row in csv.DictReader(f):
                stid = int(row["stationID"])
                name = row["stationName"]
                self.stations[stid] = {
                    "name": name,
                    "system": int(row["solarSystemID"]),
                    "pos": (float(row["x"]), float(row["y"]), float(row["z"])),
                }
                self.station_by_name[name] = stid
                self.station_by_lower.setdefault(name.lower(), stid)

    def gate_pos(self, src, dest):
        return self.gates.get((src, dest), (0.0, 0.0, 0.0))

    def resolve(self, name):
        if name in self.station_by_name:
            return ("station", self.station_by_name[name])
        if name in self.system_by_name:
            return ("system", self.system_by_name[name])
        low = name.strip().lower()
        if low in self.station_by_lower:
            return ("station", self.station_by_lower[low])
        if low in self.system_by_lower:
            return ("system", self.system_by_lower[low])
        return None


def dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def warp_time(distance_m, warp_speed_au, top_speed):
    if distance_m <= 0:
        return 0.0
    k_a = warp_speed_au
    k_d = min(warp_speed_au / 3.0, 2.0)
    v_warp = warp_speed_au * AU_IN_M
    v_drop = min(top_speed / 2.0, 100.0)
    if v_drop <= 0:
        v_drop = 1e-9  # stationary ship: avoid log(inf)
    d_a = AU_IN_M
    d_d = v_warp / k_d
    d_min = d_a + d_d
    cruise = 0.0
    if distance_m < d_min:
        v_warp = distance_m * k_a * k_d / (k_a + k_d)
    else:
        cruise = (distance_m - d_min) / v_warp
    t_accel = math.log(v_warp / k_a) / k_a if v_warp > k_a else 0.0
    t_decel = math.log(v_warp / v_drop) / k_d if v_warp > v_drop else 0.0
    return t_accel + cruise + t_decel


def format_security(sec):
    r = math.floor(sec * 10 + 0.5) / 10.0
    if r == 0:
        r = 0.0
    return "%.1f" % r


def format_time(seconds):
    minutes = int(math.ceil(seconds / 60.0 - 1e-9)) if seconds > 0 else 0
    return "%02d:%02d" % (minutes // 60, minutes % 60)


class Ship:
    def __init__(self, align, top_speed, warp_speed, dock_time, gate_time,
                 freighter=False, cargo_size=0.0, move_cargo=0.0):
        self.align = align
        self.top_speed = top_speed
        self.warp_speed = warp_speed
        self.dock_time = dock_time
        self.gate_time = gate_time
        self.freighter = freighter
        self.cargo_size = cargo_size
        self.move_cargo = move_cargo


def sec_class(sec):
    """0 = high sec, 1 = low sec, 2 = null sec (using displayed rounding)."""
    r = float(format_security(sec))
    if r >= 0.5:
        return 0
    if r > 0.0:
        return 1
    return 2


def plan(u, start, end, ship, lock=None):
    """Return (systems_path, total_seconds, warps, exit_lock) or None if unreachable.

    lock: (entry_src_system, seconds_since_entry) when starting docked in Zarzakh
    after having entered it through a gate; exit_lock is the same information
    when the route ends docked in Zarzakh.
    """
    align = float(math.ceil(ship.align))
    gate_t = ship.gate_time
    dock_t = ship.dock_time

    def travel(a, b):
        return align + warp_time(dist(a, b), ship.warp_speed, ship.top_speed)

    zarzakh = u.system_by_name.get("Zarzakh")
    s_kind, s_id = start
    e_kind, e_id = end

    if s_kind == "station":
        start_node = ("station", s_id)
        start_sys = u.stations[s_id]["system"]
    else:
        start_sys = s_id
        neigh = sorted(u.adj.get(s_id, ()), key=lambda x: u.systems[x]["name"])
        start_node = ("gate", s_id, neigh[0], False) if neigh else ("space", s_id)

    if s_kind != "station" or start_sys != zarzakh:
        lock = None
    if e_kind == "system" and start_sys == e_id:
        return [start_sys], 0.0, 0, None
    if e_kind == "station" and s_kind == "station" and s_id == e_id:
        return [start_sys], 0.0, 0, lock

    def pos_of(node):
        if node[0] == "station":
            return u.stations[node[1]]["pos"]
        if node[0] == "gate":
            return u.gate_pos(node[1], node[2])
        return (0.0, 0.0, 0.0)

    def sys_of(node):
        if node[0] == "station":
            return u.stations[node[1]]["system"]
        return node[1]

    def penalty(sysid):
        if not ship.freighter:
            return 0
        c = sec_class(u.systems[sysid]["security"])
        return None if c == 2 else c

    # Costs are tuples (low-sec systems entered [freighters only], seconds).
    GOAL = ("goal",)
    zero = (0, 0.0)
    best = {start_node: zero}
    prev = {start_node: None}
    heap = [(zero, 0, start_node)]
    counter = 1
    INF = (math.inf, math.inf)

    def relax(nxt, nc, frm, warp):
        nonlocal counter
        b = best.get(nxt, INF)
        if nc[0] < b[0] or (nc[0] == b[0] and nc[1] < b[1] - 1e-9):
            best[nxt] = nc
            prev[nxt] = (frm, warp)
            heapq.heappush(heap, (nc, counter, nxt))
            counter += 1

    while heap:
        c, _, node = heapq.heappop(heap)
        if c != best.get(node):
            continue
        if node == GOAL:
            break
        pen, t = c
        if node[0] == "arrive":
            relax(GOAL, c, node, 0)
            continue
        cur_sys = sys_of(node)
        here = pos_of(node)
        undock = dock_t if node[0] == "station" else 0.0
        if e_kind == "station" and u.stations[e_id]["system"] == cur_sys and node != ("station", e_id):
            relax(GOAL, (pen, t + undock + travel(here, u.stations[e_id]["pos"]) + dock_t), node, 1)
        for nb in u.adj.get(cur_sys, ()):
            p = penalty(nb)
            if p is None:
                continue
            warp = 1
            if node[0] == "gate" and node[2] == nb:
                move = 0.0  # already sitting on that gate
                warp = 0
            else:
                move = undock + travel(here, u.gate_pos(cur_sys, nb))
            if cur_sys == zarzakh and node[0] == "gate" and node[3] and node[2] != nb:
                # Gate lock: cannot leave through another gate until 6h after entry.
                move = max(move, ZARZAKH_LOCK_SECONDS)
            elif lock is not None and node == start_node and lock[0] != nb:
                move = max(move, ZARZAKH_LOCK_SECONDS - lock[1])
            nc = (pen + p, t + move + gate_t)
            if e_kind == "system" and nb == e_id:
                relax(("arrive", nb, cur_sys), nc, node, warp)
            else:
                relax(("gate", nb, cur_sys, nb == zarzakh), nc, node, warp)

    if GOAL not in best:
        return None
    path = []
    warps = 0
    n = GOAL
    while n is not None:
        path.append(n)
        pv = prev.get(n)
        if pv is None:
            break
        n, w = pv
        warps += w
    path.reverse()
    total = best[GOAL][1]
    exit_lock = None
    if e_kind == "station" and u.stations[e_id]["system"] == zarzakh:
        for n in path:
            if n[0] == "gate" and n[1] == zarzakh and n[3]:
                exit_lock = (n[2], total - best[n][1])
        if exit_lock is None and lock is not None:
            exit_lock = (lock[0], lock[1] + total)
    systems = []
    for n in path:
        if n == GOAL:
            continue
        s = n[1] if n[0] == "arrive" else sys_of(n)
        if not systems or systems[-1] != s:
            systems.append(s)
    return systems, total, warps, exit_lock


class HaulError(Exception):
    pass


def loc_name(u, loc):
    if loc[0] == "station":
        return u.stations[loc[1]]["name"]
    return u.systems[loc[1]]["name"]


def fmt_m3(x):
    return "{:,.2f} m3".format(x + 0.0)


def _num(val, what, strict, integer=False):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        try:
            val = float(val)
        except (TypeError, ValueError):
            raise HaulError("invalid value for %s" % what)
    val = float(val)
    if math.isnan(val) or math.isinf(val) or (val <= 0 if strict else val < 0):
        raise HaulError("%s must be %s 0" % (what, ">" if strict else ">="))
    return val


def load_yaml(path, what):
    import yaml
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except OSError as e:
        raise HaulError("cannot read %s '%s': %s" % (what, path, e))
    except yaml.YAMLError as e:
        raise HaulError("invalid %s '%s': %s" % (what, path, e))


SHIP_TYPES = ("Deep Space Transport", "Blockade Runner", "Freighter")


def load_ship(config_path, ship_name):
    cfg = load_yaml(config_path, "config")
    if not isinstance(cfg, dict):
        raise HaulError("invalid config: expected a mapping")
    ships = cfg.get("ships")
    if not isinstance(ships, dict):
        raise HaulError("invalid config: missing 'ships'")
    times = cfg.get("times")
    if not isinstance(times, dict):
        raise HaulError("invalid config: missing 'times'")
    sc = ships.get(ship_name)
    if sc is None:
        for k, v in ships.items():
            if str(k).lower() == ship_name.lower():
                sc = v
                break
    if not isinstance(sc, dict):
        raise HaulError("unknown ship '%s'" % ship_name)
    for key in ("align", "top_speed", "warp_speed", "cargo_size"):
        if key not in sc:
            raise HaulError("ship '%s' missing '%s'" % (ship_name, key))
    for key in ("dock", "gate", "move_cargo"):
        if key not in times:
            raise HaulError("config times missing '%s'" % key)
    stype = sc.get("type")
    if stype is not None and str(stype) not in SHIP_TYPES:
        raise HaulError("ship '%s' has invalid type '%s'" % (ship_name, stype))
    return Ship(
        _num(sc["align"], "align", True),
        _num(sc["top_speed"], "top_speed", False),
        _num(sc["warp_speed"], "warp_speed", True),
        _num(times["dock"], "dock", True),
        _num(times["gate"], "gate", True),
        freighter=(str(stype) == "Freighter"),
        cargo_size=_num(sc["cargo_size"], "cargo_size", False),
        move_cargo=_num(times["move_cargo"], "move_cargo", True),
    )


def load_manifest(u, path):
    """Return (start_cargo, [(loc, cargo_or_None), ...])."""
    if path is None:
        return 0.0, []
    m = load_yaml(path, "manifest")
    if m is None:
        return 0.0, []
    if not isinstance(m, dict):
        raise HaulError("invalid manifest: expected a mapping")
    sc = m.get("start_cargo")
    start_cargo = 0.0 if sc is None else _num(sc, "start_cargo", False)
    wps = m.get("waypoints") or []
    if not isinstance(wps, list):
        raise HaulError("invalid manifest: 'waypoints' must be a list")
    out = []
    for w in wps:
        if isinstance(w, str):
            w = {"name": w}
        if not isinstance(w, dict) or "name" not in w:
            raise HaulError("invalid manifest waypoint: %r" % (w,))
        loc = u.resolve(str(w["name"]))
        if loc is None:
            raise HaulError("unknown waypoint '%s'" % w["name"])
        c = w.get("cargo")
        out.append((loc, None if c is None else _num(c, "cargo", False)))
    return start_cargo, out


EPS = 1e-6


class Hauler:
    def __init__(self, u, ship, start, end, start_cargo, waypoints):
        self.u = u
        self.ship = ship
        self.start = start
        self.end = end
        self.cache = {}
        # Pickup locations, in visiting order.
        self.pickups = []  # (loc, amount)
        # Trip-1 itinerary: list of ('pickup', idx) / ('pass', loc)
        self.first_items = []
        if start_cargo > EPS:
            self.pickups.append((start, start_cargo))
            self.start_pickup = 0
        else:
            self.start_pickup = None
        for loc, c in waypoints:
            if c is not None and c > EPS:
                self.first_items.append(("pickup", len(self.pickups)))
                self.pickups.append((loc, c))
            else:
                self.first_items.append(("pass", loc))

    def seg(self, a, b, lock=None):
        if lock is not None:
            lock = (lock[0], round(lock[1], 6))
        key = (a, b, lock)
        if key not in self.cache:
            r = plan(self.u, a, b, self.ship, lock)
            if r is None:
                raise HaulError("no route found from '%s' to '%s'"
                                % (loc_name(self.u, a), loc_name(self.u, b)))
            self.cache[key] = r
        return self.cache[key]

    def sys_line(self, systems):
        u = self.u
        return "GO: " + " -> ".join(
            "%s (%s)" % (u.systems[s]["name"], format_security(u.systems[s]["security"]))
            for s in systems)

    def run_trip(self, first, loads, trip_no, lock=None):
        """loads: {pickup_idx: amount}.

        Returns (time, lines, warps_with_cargo, final_lock)."""
        lines = []
        t = 0.0
        hold = 0.0
        warps_cargo = 0
        if first:
            lock = None
        ship = self.ship
        if first:
            cur = self.start
            lines.append("START: %s" % loc_name(self.u, self.start))
            items = []
            if self.start_pickup is not None and self.start_pickup in loads:
                amt = loads[self.start_pickup]
                lines.append("LOAD: %s" % fmt_m3(amt))
                hold += amt
                t += ship.move_cargo
            for kind, v in self.first_items:
                if kind == "pass":
                    items.append((v, None))
                else:
                    # Trip 1 always visits every waypoint in manifest order,
                    # even if nothing is loaded there this trip.
                    items.append((self.pickups[v][0], loads.get(v)))
        else:
            cur = self.end
            lines.append("[--- TRIP %d ---]" % trip_no)
            items = [(self.pickups[i][0], loads[i]) for i in sorted(loads)]
        items.append((self.end, None))

        for idx, (dest, amt) in enumerate(items):
            last = idx == len(items) - 1
            systems, st, warps, nlock = self.seg(cur, dest, lock)
            moved = not (st == 0.0 and len(systems) <= 1)
            if moved:
                if cur[0] == "station":
                    lines.append("UNDOCK")
                if len(systems) > 1:
                    lines.append(self.sys_line(systems))
                if dest[0] == "station":
                    lines.append("DOCK: %s" % loc_name(self.u, dest))
                t += st
                if hold > EPS:
                    warps_cargo += warps
                cur = dest
                lock = nlock
            if amt is not None and amt > EPS:
                lines.append("LOAD: %s" % fmt_m3(amt))
                hold += amt
                t += ship.move_cargo
                if lock is not None:
                    lock = (lock[0], lock[1] + ship.move_cargo)
            if last and hold > EPS:
                lines.append("UNLOAD: %s" % fmt_m3(hold))
                t += ship.move_cargo
                if lock is not None:
                    lock = (lock[0], lock[1] + ship.move_cargo)
        if lock is not None:
            lock = (lock[0], round(lock[1], 6))
        return t, lines, warps_cargo, lock

    def options(self, rem, first):
        """Yield load dicts {idx: amount} for one trip."""
        avail = [i for i, r in enumerate(rem) if r > EPS]
        cap = self.ship.cargo_size
        if not avail:
            if first:
                yield {}
            return
        n = len(avail)
        vals = [rem[i] for i in avail]
        sums = [0.0] * (1 << n)
        for mask in range(1, 1 << n):
            low = mask & -mask
            k = low.bit_length() - 1
            sums[mask] = sums[mask ^ low] + vals[k]
        for mask in range(1, 1 << n):
            total = sums[mask]
            if total <= cap + EPS:
                yield {avail[k]: vals[k] for k in range(n) if mask >> k & 1}
                continue
            for p in range(n):
                if not mask >> p & 1:
                    continue
                left = cap - sums[mask ^ (1 << p)]
                if left > EPS and left < vals[p] - EPS:
                    d = {avail[k]: vals[k] for k in range(n) if mask >> k & 1}
                    d[avail[p]] = left
                    yield d

    def solve(self):
        rem0 = tuple(a for _, a in self.pickups)
        total = sum(rem0)
        if total > EPS and self.ship.cargo_size <= EPS:
            raise HaulError("ship has no cargo capacity")
        start_state = (True, rem0, None)
        # cost: (rounded time, keys); exact time tracked separately
        best = {start_state: ((0.0, ()), 0.0, None, None)}
        heap = [((0.0, (), (0.0, ())), 0, start_state)]
        counter = 1
        trip_cache = {}
        cap = self.ship.cargo_size
        lb_cache = {}

        def h(rem):
            """Admissible lower bound on remaining time (after trip 1)."""
            left = sum(rem)
            if left <= EPS:
                return 0.0
            idx = [i for i, r in enumerate(rem) if r > EPS]
            mc2 = 2 * self.ship.move_cargo
            for i in idx:
                if i not in lb_cache:
                    loc = self.pickups[i][0]
                    lb_cache[i] = (self.seg(self.end, loc)[1], self.seg(loc, self.end)[1])
            # Sum over trips of the largest round trip they include, bounded via
            # thresholds: trips reaching pickups with round trip >= rt_j must
            # number at least ceil(cargo at those pickups / cap).
            rts = sorted(((lb_cache[i][0] + lb_cache[i][1] + mc2, rem[i]) for i in idx),
                         reverse=True)
            best_h = 0.0
            cum = 0.0
            for j, (rt, r) in enumerate(rts):
                cum += r
                nxt = rts[j + 1][0] if j + 1 < len(rts) else 0.0
                best_h += max(1, int(math.ceil(cum / cap - 1e-9))) * (rt - nxt)
            return best_h * (1 - 1e-9)

        while heap:
            fcost, _, state = heapq.heappop(heap)
            cost = best[state][0]
            if fcost[2] != cost:
                continue
            first, rem, lock = state
            if not first and all(r <= EPS for r in rem):
                return self._rebuild(best, state)
            exact = best[state][1]
            trip_no = len(cost[1]) + 1
            for loads in self.options(rem, first):
                new_rem = list(rem)
                finished = 0
                for i, a in loads.items():
                    new_rem[i] = round(new_rem[i] - a, 6)
                    if new_rem[i] <= EPS:
                        new_rem[i] = 0.0
                        finished += 1
                ck = (first, tuple(sorted(loads.items())), lock)
                tinfo = trip_cache.get(ck)
                if tinfo is None:
                    tt, lines, wc, nl = self.run_trip(first, loads, 0, lock)
                    tinfo = trip_cache[ck] = (tt, "\n".join(lines if first else lines[1:]), wc, nl)
                ns = (False, tuple(new_rem), tinfo[3])
                tt = tinfo[0]
                nexact = exact + tt
                rt = round(nexact, 6)
                b = best.get(ns)
                if b is not None and b[0][0] < rt:
                    continue
                ncost = (rt, cost[1] + ((-finished, tinfo[2], tinfo[1]),))
                if b is None or ncost < b[0]:
                    best[ns] = (ncost, nexact, state, loads)
                    f = (round(nexact + h(ns[1]), 6), ncost[1], ncost)
                    heapq.heappush(heap, (f, counter, ns))
                    counter += 1
        raise HaulError("no hauling plan found")

    def _rebuild(self, best, state):
        trips = []
        s = state
        while best[s][2] is not None:
            _, _, ps, loads = best[s]
            trips.append((ps[0], loads, ps[2]))
            s = ps
        trips.reverse()
        lines = []
        total_t = 0.0
        moved = 0.0
        for n, (first, loads, lock) in enumerate(trips, 1):
            t, ls, _, _ = self.run_trip(first, loads, n, lock)
            total_t += t
            moved += sum(loads.values())
            lines.extend(ls)
        return lines, total_t, moved


def run_manifest_mode(args):
    try:
        ship = load_ship(args.config, args.ship)
        u = Universe(args.sde)
        start = u.resolve(args.start)
        if start is None:
            raise HaulError("unknown start '%s'" % args.start)
        end = u.resolve(args.end)
        if end is None:
            raise HaulError("unknown end '%s'" % args.end)
        start_cargo, wps = load_manifest(u, args.manifest)
        h = Hauler(u, ship, start, end, start_cargo, wps)
        lines, total_t, moved = h.solve()
    except HaulError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 1
    lines.append("DONE: %s" % format_time(total_t))
    if moved > EPS:
        lines.append("MOVED: %s" % fmt_m3(moved))
    print("\n".join(lines))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="Plan a route in New Eden.")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--align", type=float)
    p.add_argument("--top-speed", type=float)
    p.add_argument("--warp-speed", type=float)
    p.add_argument("--dock-time", type=float)
    p.add_argument("--gate-time", type=float)
    p.add_argument("--manifest")
    p.add_argument("--config")
    p.add_argument("--ship")
    p.add_argument("--sde", required=True)
    args = p.parse_args(argv)

    if args.config is not None or args.ship is not None or args.manifest is not None:
        if args.config is None or args.ship is None:
            p.error("--config and --ship are required in hauling mode")
        return run_manifest_mode(args)

    for name in ("align", "top_speed", "warp_speed", "dock_time", "gate_time"):
        if getattr(args, name) is None:
            p.error("--%s is required" % name.replace("_", "-"))

    checks = (("--align", args.align, True), ("--top-speed", args.top_speed, False),
              ("--warp-speed", args.warp_speed, True), ("--dock-time", args.dock_time, True),
              ("--gate-time", args.gate_time, True))
    for name, val, strict in checks:
        if math.isnan(val) or math.isinf(val) or (val <= 0 if strict else val < 0):
            p.error("%s must be %s 0" % (name, ">" if strict else ">="))

    u = Universe(args.sde)
    start = u.resolve(args.start)
    if start is None:
        print("ERROR: unknown start '%s'" % args.start, file=sys.stderr)
        return 1
    end = u.resolve(args.end)
    if end is None:
        print("ERROR: unknown end '%s'" % args.end, file=sys.stderr)
        return 1

    ship = Ship(args.align, args.top_speed, args.warp_speed, args.dock_time, args.gate_time)
    result = plan(u, start, end, ship)
    if result is None:
        print("ERROR: no route found", file=sys.stderr)
        return 1
    systems, total, _, _ = result

    out = []
    if start[0] == "station":
        out.append("START: %s" % u.stations[start[1]]["name"])
    else:
        out.append("START: %s" % u.systems[start[1]]["name"])
    moved = total > 0
    if start[0] == "station" and moved:
        out.append("UNDOCK")
    if len(systems) > 1:
        out.append("GO: " + " -> ".join(
            "%s (%s)" % (u.systems[s]["name"], format_security(u.systems[s]["security"]))
            for s in systems))
    if end[0] == "station" and moved:
        out.append("DOCK: %s" % u.stations[end[1]]["name"])
    out.append("DONE: %s" % format_time(total))
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
