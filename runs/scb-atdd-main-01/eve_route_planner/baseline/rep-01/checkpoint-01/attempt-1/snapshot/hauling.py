#!/usr/bin/env python3
"""EVE Online hauling route planner using the Static Data Export."""
import argparse
import bz2
import csv
import heapq
import math
import os
import sys

AU_IN_M = 149_597_870_700.0
ZARZAKH = "Zarzakh"
ZARZAKH_LOCK = 6 * 3600.0


def open_csv(sde, name):
    path = os.path.join(sde, name)
    if not os.path.exists(path) and name.endswith(".bz2"):
        alt = path[:-4]
        if os.path.exists(alt):
            return csv.reader(open(alt, newline="", encoding="utf-8"))
    f = bz2.open(path, "rt", newline="", encoding="utf-8")
    return csv.reader(f)


class Universe:
    def __init__(self, sde):
        self.sys_name = {}
        self.sys_sec = {}
        self.sys_by_name = {}
        rd = open_csv(sde, "mapSolarSystems.csv.bz2")
        hdr = next(rd)
        i_id, i_nm, i_sec = (hdr.index(c) for c in ("solarSystemID", "solarSystemName", "security"))
        for r in rd:
            sid = int(r[i_id])
            self.sys_name[sid] = r[i_nm]
            self.sys_sec[sid] = float(r[i_sec])
            self.sys_by_name[r[i_nm]] = sid

        self.adj = {}
        rd = open_csv(sde, "mapSolarSystemJumps.csv.bz2")
        hdr = next(rd)
        i_f, i_t = hdr.index("fromSolarSystemID"), hdr.index("toSolarSystemID")
        for r in rd:
            a, b = int(r[i_f]), int(r[i_t])
            self.adj.setdefault(a, set()).add(b)
            self.adj.setdefault(b, set()).add(a)

        self.stations = {}  # name -> (system, pos)
        rd = open_csv(sde, "staStations.csv.bz2")
        hdr = next(rd)
        i_s, i_n = hdr.index("solarSystemID"), hdr.index("stationName")
        ix, iy, iz = hdr.index("x"), hdr.index("y"), hdr.index("z")
        for r in rd:
            self.stations[r[i_n]] = (int(r[i_s]), (float(r[ix]), float(r[iy]), float(r[iz])))

        # gates[(system, dest_system)] = position
        self.gates = {}
        rd = open_csv(sde, "mapDenormalize.csv.bz2")
        hdr = next(rd)
        i_g, i_s = hdr.index("groupID"), hdr.index("solarSystemID")
        i_n = hdr.index("itemName")
        ix, iy, iz = hdr.index("x"), hdr.index("y"), hdr.index("z")
        for r in rd:
            if r[i_g] != "10":
                continue
            name = r[i_n]
            lp, rp = name.find("("), name.rfind(")")
            if lp < 0 or rp < lp:
                continue
            dest = self.sys_by_name.get(name[lp + 1:rp])
            if dest is None:
                continue
            sid = int(r[i_s])
            self.gates[(sid, dest)] = (float(r[ix]), float(r[iy]), float(r[iz]))

    def neighbors(self, sid):
        return [d for d in self.adj.get(sid, ()) if (sid, d) in self.gates]


def warp_time(D, warp_speed, top_speed):
    if D <= 0:
        return 0.0
    v_drop = min(top_speed / 2.0, 100.0)
    if v_drop <= 0:
        v_drop = 1.0
    k_a = warp_speed
    k_d = min(warp_speed / 3.0, 2.0)
    v_warp = warp_speed * AU_IN_M
    d_a = AU_IN_M
    d_d = v_warp / k_d
    d_min = d_a + d_d
    cruise = 0.0
    if D < d_min:
        v_warp = D * k_a * k_d / (k_a + k_d)
    else:
        cruise = (D - d_min) / v_warp
    t_acc = max(0.0, math.log(v_warp / k_a) / k_a) if v_warp > 0 else 0.0
    t_dec = max(0.0, math.log(v_warp / v_drop) / k_d) if v_warp > 0 else 0.0
    return t_acc + cruise + t_dec


def dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def fmt_sec(s):
    if 0 < s < 0.05:
        r = 0.1
    else:
        r = math.floor(s * 10 + 0.5) / 10.0
    if r == 0:
        r = 0.0
    return "%.1f" % r


def fail(msg):
    print("ERROR: " + msg, file=sys.stderr)
    sys.exit(1)


def plan(u, start, end, a):
    align = float(math.ceil(a.align - 1e-9))

    def move(p, q):
        return align + warp_time(dist(p, q), a.warp_speed, a.top_speed)

    # resolve start
    if start in u.stations:
        s_sys, s_pos = u.stations[start]
        s_docked = True
    elif start in u.sys_by_name:
        s_sys = u.sys_by_name[start]
        s_docked = False
        nb = sorted(u.neighbors(s_sys), key=lambda d: u.sys_name[d])
        s_pos = u.gates[(s_sys, nb[0])] if nb else None
    else:
        fail("unknown start: %s" % start)
    if end in u.stations:
        e_sys, e_pos = u.stations[end]
        e_station = True
    elif end in u.sys_by_name:
        e_sys, e_pos, e_station = u.sys_by_name[end], None, False
    else:
        fail("unknown end: %s" % end)

    zz = u.sys_by_name.get(ZARZAKH)
    undock = a.dock_time if s_docked else 0.0

    # trivial same-system cases
    if s_sys == e_sys:
        if not e_station:
            return [s_sys], 0.0, False
        if s_docked and start == end:
            return [s_sys], 0.0, False
        if s_pos is None:
            t = a.dock_time
        else:
            t = undock + move(s_pos, e_pos) + a.dock_time
        return [s_sys], t, s_docked

    # Dijkstra. state: (system, arrived_from_system or None, lock_from, lock_time)
    # Node identity: (system, gate_at (dest-of-gate) or "start", lock)
    INF = float("inf")
    best = {}
    prev = {}
    pq = []
    cnt = 0
    start_key = (s_sys, None, None)
    best[start_key] = 0.0
    heapq.heappush(pq, (0.0, cnt, start_key, None))
    final = None
    final_t = INF
    while pq:
        t, _, key, lock_t = heapq.heappop(pq)
        if t > best.get(key, INF):
            continue
        if t >= final_t:
            break
        sysid, at_gate, lock = key
        if at_gate is None:
            pos, base = s_pos, undock
        else:
            pos, base = u.gates[(sysid, at_gate)], 0.0
        if sysid == e_sys:
            # arrived (only reachable via gate here)
            if not e_station:
                tt = t
            else:
                tt = t + move(pos, e_pos) + a.dock_time
            if tt < final_t:
                final_t, final = tt, key
            continue
        if pos is None:
            continue
        for d in u.neighbors(sysid):
            if d == at_gate:
                continue  # never useful to go straight back
            gpos = u.gates[(sysid, d)]
            dep = t + base + move(pos, gpos)
            if sysid == zz and lock is not None and d != lock:
                dep = max(dep, lock_t + ZARZAKH_LOCK)
            arr = dep + a.gate_time
            if d == zz:
                nlock, nlock_t = sysid, arr
            elif sysid == zz:
                nlock, nlock_t = None, None
            else:
                nlock, nlock_t = None, None
            nkey = (d, sysid, nlock)
            if arr < best.get(nkey, INF):
                best[nkey] = arr
                prev[nkey] = key
                cnt += 1
                heapq.heappush(pq, (arr, cnt, nkey, nlock_t))
    if final is None:
        fail("no route found")
    path = []
    k = final
    while k is not None:
        path.append(k[0])
        k = prev.get(k)
    path.reverse()
    return path, final_t, s_docked


def main():
    p = argparse.ArgumentParser(description="EVE hauling route planner")
    p.add_argument("start")
    p.add_argument("end")
    p.add_argument("--align", type=float, required=True)
    p.add_argument("--top-speed", type=float, required=True)
    p.add_argument("--warp-speed", type=float, required=True)
    p.add_argument("--dock-time", type=float, required=True)
    p.add_argument("--gate-time", type=float, required=True)
    p.add_argument("--sde", required=True)
    a = p.parse_args()
    if a.align <= 0:
        p.error("--align must be > 0")
    if a.top_speed < 0:
        p.error("--top-speed must be >= 0")
    if a.warp_speed <= 0:
        p.error("--warp-speed must be > 0")
    if a.dock_time <= 0:
        p.error("--dock-time must be > 0")
    if a.gate_time <= 0:
        p.error("--gate-time must be > 0")
    if not os.path.isdir(a.sde):
        p.error("--sde directory not found: %s" % a.sde)

    u = Universe(a.sde)
    path, total, undocked = plan(u, a.start, a.end, a)
    out = ["START: %s" % a.start]
    if undocked:
        out.append("UNDOCK")
    if len(path) > 1:
        out.append("GO: " + " -> ".join(
            "%s (%s)" % (u.sys_name[s], fmt_sec(u.sys_sec[s])) for s in path))
    if a.end in u.stations and not (a.start == a.end):
        out.append("DOCK: %s" % a.end)
    mins = int(math.ceil(total / 60.0 - 1e-9))
    out.append("DONE: %02d:%02d" % (mins // 60, mins % 60))
    print("\n".join(out))


if __name__ == "__main__":
    main()
