"""Contract hauling planner (the `contracts` command of hauling.py)."""
import json
import math
import os
from types import SimpleNamespace

import hauling as H
import cargo as C

EPS = 1e-6
DEFAULT_EHP = {"Deep Space Transport": 60_000.0, "Freighter": 300_000.0}


# ---------------------------------------------------------------- loading

def load_ships(path):
    data = C._load_yaml(path, "config")
    if not isinstance(data, dict):
        H.fail("config must be a mapping")
    ships = data.get("ships")
    if not isinstance(ships, dict) or not ships:
        H.fail("config is missing 'ships'")
    times = data.get("times")
    if not isinstance(times, dict):
        H.fail("config is missing 'times'")
    for key in ("dock", "gate", "move_cargo"):
        if key not in times:
            H.fail(f"config times is missing '{key}'")
    dock = C._num(times["dock"], "dock", positive=True)
    gate = C._num(times["gate"], "gate", positive=True)
    move = C._num(times["move_cargo"], "move_cargo", nonneg=True)

    def opt(key):
        v = data.get(key)
        return None if v is None else C._num(v, key)

    min_ipj = opt("min_isk_per_jump")
    max_ipe = opt("max_isk_per_ehp")

    out = []
    for name, ship in ships.items():
        name = str(name)
        if not isinstance(ship, dict):
            H.fail(f"ship {name} must be a mapping")
        stype = ship.get("type")
        if stype not in C.SHIP_TYPES:
            H.fail(f"invalid ship type: {stype}")
        for key in ("align", "top_speed", "warp_speed", "cargo_size"):
            if key not in ship:
                H.fail(f"ship {name} is missing '{key}'")
        if ship.get("ehp") is not None:
            ehp = C._num(ship["ehp"], f"ship {name} ehp", nonneg=True)
        else:
            ehp = DEFAULT_EHP.get(stype, 0.0)
        params = SimpleNamespace(
            align=C._num(ship["align"], "align", positive=True),
            top_speed=C._num(ship["top_speed"], "top_speed", nonneg=True),
            warp_speed=C._num(ship["warp_speed"], "warp_speed", positive=True),
            dock_time=dock,
            gate_time=gate,
        )
        cap = C._num(ship["cargo_size"], "cargo_size", nonneg=True)
        if stype == "Blockade Runner" or max_ipe is None:
            max_value = math.inf
        else:
            max_value = max_ipe * ehp
        out.append(SimpleNamespace(name=name, type=stype, params=params, cargo=cap,
                                   ehp=ehp, max_value=max_value))
    return out, move, min_ipj


def load_contracts(path):
    if not os.path.isfile(path):
        H.fail(f"contracts file not found: {path}")
    out = []
    cid = 0
    with open(path, "r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            if not line.strip():
                continue
            cid += 1
            try:
                d = json.loads(line)
            except json.JSONDecodeError as e:
                H.fail(f"invalid contract on line {lineno}: {e}")
            if not isinstance(d, dict):
                H.fail(f"invalid contract on line {lineno}")
            for k in ("start", "end", "m3", "reward"):
                if d.get(k) is None:
                    H.fail(f"contract on line {lineno} is missing '{k}'")
            out.append(SimpleNamespace(
                id=cid,
                start=str(d["start"]),
                end=str(d["end"]),
                m3=C._num(d["m3"], "m3", nonneg=True),
                reward=C._num(d["reward"], "reward"),
                collateral=C._num(d.get("collateral") or 0, "collateral"),
                value=C._num(d.get("actual_value") or 0, "actual_value"),
                issuer=str(d.get("issuer") or ""),
            ))
    return out


# ---------------------------------------------------------------- planning

class Planner:
    def __init__(self, uni, locs, ship, move, contracts, min_ipj, target_iph, max_time):
        self.h = C.Hauler(uni, locs, ship.params, ship.type == "Freighter", ship.cargo, move)
        self.ship = ship
        self.move = move
        self.contracts = contracts  # list of (contract, pickup idx, drop idx)
        self.min_ipj = min_ipj
        self.target_iph = target_iph
        self.max_time = max_time

    def T(self, a, b):
        return self.h.seg(a, b)[0]

    def J(self, a, b):
        p = self.h.seg(a, b)[1]
        return 0 if p is None else len(p) - 1

    def best_insertion(self, events, total, c, p, d):
        """Cheapest feasible insertion of contract c. Returns (dt, dj, i, j) or None."""
        cap, maxv = self.ship.cargo, self.ship.max_value
        if c.m3 > cap + EPS or c.value > maxv + EPS:
            return None
        n = len(events)
        S = [0] + [e[0] for e in events] + [0]
        vol, val = [], []
        cv = cw = 0.0
        for loc, con, pick in events:
            sgn = 1 if pick else -1
            cv += sgn * con.m3
            cw += sgn * con.value
            vol.append(cv)
            val.append(cw)
        T, J = self.T, self.J
        best = None
        for i in range(n + 1):
            before_v = vol[i - 1] if i > 0 else 0.0
            before_w = val[i - 1] if i > 0 else 0.0
            if before_v + c.m3 > cap + EPS or before_w + c.value > maxv + EPS:
                continue
            a, b = S[i], S[i + 1]
            base_t = T(a, b)
            base_j = J(a, b)
            pt = T(a, p) + T(p, b) - base_t
            pj = J(a, p) + J(p, b) - base_j
            for j in range(i, n + 1):
                if j > i:
                    k = j - 1  # original event now carried along with c
                    if vol[k] + c.m3 > cap + EPS or val[k] + c.value > maxv + EPS:
                        break
                if j == i:
                    dt = T(a, p) + T(p, d) + T(d, b) - base_t
                    dj = J(a, p) + J(p, d) + J(d, b) - base_j
                else:
                    x, y = S[j], S[j + 1]
                    dt = pt + T(x, d) + T(d, y) - T(x, y)
                    dj = pj + J(x, d) + J(d, y) - J(x, y)
                dt += 2 * self.move
                if self.max_time is not None:
                    last = d if j == n else (events[-1][0] if events else 0)
                    if total + dt - T(last, 0) > self.max_time + EPS:
                        continue
                cand = (round(dt, 6), dj, i, j)
                if best is None or cand < best:
                    best = cand
        return best

    def run(self):
        events = []
        total = 0.0
        pool = list(self.contracts)
        chosen = []
        while pool:
            best = None
            for item in pool:
                c, p, d = item
                ins = self.best_insertion(events, total, c, p, d)
                if ins is None:
                    continue
                dt, dj, i, j = ins
                if self.min_ipj is not None and dj > 0 and c.reward / dj < self.min_ipj - EPS:
                    continue
                if self.target_iph is not None and dt > EPS and \
                        c.reward / (dt / 3600.0) < self.target_iph * 1e6 - EPS:
                    continue
                ipj = c.reward / dj if dj > 0 else math.inf
                key = (-ipj, -c.reward, dt, c.issuer, c.id)
                if best is None or key < best[0]:
                    best = (key, item, ins)
            if best is None:
                break
            _, item, (dt, dj, i, j) = best
            c, p, d = item
            events.insert(j, (d, c, False))
            events.insert(i, (p, c, True))
            total += dt
            pool.remove(item)
            chosen.append(c)
        return events, chosen

    def simulate(self, events):
        """Exact replay with Zarzakh lock / entry-gate state carried across legs."""
        lk = None
        cur = 0
        total = 0.0
        jumps = 0
        legs = []
        for loc, c, pick in events + [(0, None, None)]:
            t, path, docks, lk = self.h.seg(cur, loc, lk)
            total += t
            if path is not None:
                jumps += len(path) - 1
            legs.append((cur, loc, path, t))
            cur = loc
            if c is not None:
                total += self.move
                lk = self.h.age(lk, self.move)
        return total, jumps, legs


def fmt_isk_m(v):
    return f"{v / 1e6:.2f}M"


def run_contracts(args):
    ships, move, min_ipj = load_ships(args.config)
    contracts = load_contracts(args.contracts)
    uni = H.Universe(args.sde)
    base = H.resolve(uni, args.start)
    if base is None:
        H.fail(f"unknown start location: {args.start}")

    locs = [base]
    index = {base: 0}

    def loc_idx(loc):
        if loc not in index:
            index[loc] = len(locs)
            locs.append(loc)
        return index[loc]

    items = []
    for c in contracts:
        p = H.resolve(uni, c.start)
        d = H.resolve(uni, c.end)
        if p is None or d is None:
            continue
        items.append((c, loc_idx(p), loc_idx(d)))

    max_time = None if args.max_time is None else args.max_time * 60.0
    best = None
    for ship in ships:
        pl = Planner(uni, locs, ship, move, items, min_ipj, args.target_iph, max_time)
        try:
            events, chosen = pl.run()
        except SystemExit:
            continue
        if not chosen:
            continue
        total, jumps, legs = pl.simulate(events)
        profit = sum(c.reward for c in chosen)
        key = (-round(profit, 2), round(total, 6), -ship.ehp, ship.name)
        if best is None or key < best[0]:
            best = (key, pl, events, chosen, total, jumps, legs)
    if best is None:
        print("No Good Contracts")
        return

    _, pl, events, chosen, total, jumps, legs = best
    h = pl.h
    lines = [f"SHIP: {pl.ship.name}", f"START: {h.name(0)}"]
    docked = locs[0][0] == "station"
    jumps_so_far = 0
    loaded_at = {}
    for (loc, c, pick), (a, b, path, t) in zip(events + [(0, None, None)], legs):
        if path is not None and (t > 0 or len(path) > 1 or locs[b][0] == "station"):
            if docked:
                lines.append("UNDOCK")
            if len(path) > 1:
                lines.append("GO: " + C.fmt_path(uni, path))
                jumps_so_far += len(path) - 1
            docked = locs[b][0] == "station"
            if docked:
                lines.append(f"DOCK: {h.name(b)}")
        if c is None:
            break
        if pick:
            loaded_at[c.id] = jumps_so_far
            lines.append(f"LOAD {c.issuer} (id={c.id}): {fmt_isk_m(c.reward)} ISK | "
                         f"{C.fmt_m3(c.m3)}")
        else:
            nj = jumps_so_far - loaded_at[c.id]
            lines.append(f"UNLOAD {c.issuer} (id={c.id}): {nj} Jumps | {C.fmt_m3(c.m3)}")
    moved = sum(c.m3 for c in chosen)
    profit = sum(c.reward for c in chosen)
    hours = total / 3600.0
    lines.append(f"DONE: {H.fmt_time(total)}")
    lines.append(f"MOVED: {C.fmt_m3(moved)}")
    lines.append(f"NUM CONTRACTS: {len(chosen)}")
    lines.append(f"PROFIT: {fmt_isk_m(profit)}")
    lines.append(f"ISK/M3: {(profit / moved if moved > EPS else 0.0):.2f}")
    lines.append(f"ISK/Jump: {fmt_isk_m(profit / jumps if jumps > 0 else profit)}")
    lines.append(f"ISK/Hour: {fmt_isk_m(profit / hours if hours > 0 else profit)}")
    print("\n".join(lines))
