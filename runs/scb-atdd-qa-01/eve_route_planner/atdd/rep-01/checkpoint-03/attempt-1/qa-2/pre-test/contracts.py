"""Contracts mode: pick the most profitable set of courier contracts."""
import heapq
import json
import math
import os
import sys
from decimal import Decimal, ROUND_HALF_EVEN

from cargo import (EPS, SHIP_TYPES, InputError, Router, _load_yaml, _loc_key,
                   _num, fmt_m3)
from hauling import Universe, format_duration, resolve

DEFAULT_EHP = {"deep space transport": 60_000.0, "freighter": 300_000.0}
EXACT_MAX = 8  # exact tour search up to this many contracts


# ------------------------------------------------------------------ inputs

def load_contract_config(path):
    data = _load_yaml(path, "config")
    if not isinstance(data, dict):
        raise InputError("config must be a mapping")
    ships = data.get("ships")
    if not isinstance(ships, dict) or not ships:
        raise InputError("config is missing 'ships'")
    times = data.get("times")
    if not isinstance(times, dict):
        raise InputError("config is missing 'times'")
    dock = _num(times.get("dock"), "dock")
    gate = _num(times.get("gate"), "gate")
    move = _num(times.get("move_cargo"), "move_cargo", strict=False)
    out = []
    for name, s in ships.items():
        if not isinstance(s, dict):
            raise InputError(f"invalid ship: {name}")
        stype = str(s.get("type", "")).strip().lower()
        if stype not in SHIP_TYPES:
            raise InputError(f"invalid ship type: {s.get('type')}")
        ehp = s.get("ehp")
        if ehp is None:
            ehp = DEFAULT_EHP.get(stype, math.inf)
        else:
            ehp = _num(ehp, "ehp", strict=False)
        out.append({
            "name": str(name),
            "type": stype,
            "align": _num(s.get("align"), "align"),
            "top_speed": _num(s.get("top_speed"), "top_speed", strict=False),
            "warp_speed": _num(s.get("warp_speed"), "warp_speed"),
            "cargo": _num(s.get("cargo_size"), "cargo_size", strict=False),
            "ehp": ehp,
            "dock": dock, "gate": gate, "move": move,
        })
    min_ipj = data.get("min_isk_per_jump")
    # expressed in millions of ISK, like --target-iph and ISK/Jump output
    min_ipj = None if min_ipj is None else _num(
        min_ipj, "min_isk_per_jump", strict=False) * 1_000_000
    max_ipe = data.get("max_isk_per_ehp")
    max_ipe = None if max_ipe is None else _num(max_ipe, "max_isk_per_ehp",
                                                strict=False)
    return out, min_ipj, max_ipe


def _dec(v, what, allow_negative=False):
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise InputError(f"{what} must be a number")
    try:
        d = Decimal(str(v))
    except Exception:
        raise InputError(f"{what} must be a number")
    if not d.is_finite() or (d < 0 and not allow_negative):
        raise InputError(f"{what} must be >= 0")
    return d


def load_contracts(path, uni):
    if not os.path.isfile(path):
        raise InputError(f"contracts file not found: {path}")
    out = []
    with open(path, encoding="utf-8") as f:
        n = 0
        for lineno, line in enumerate(f, 1):
            if not line.strip():
                continue
            n += 1
            try:
                c = json.loads(line)
            except json.JSONDecodeError as e:
                raise InputError(f"invalid contract on line {lineno}: {e}")
            if not isinstance(c, dict):
                raise InputError(f"invalid contract on line {lineno}")
            s = resolve(uni, str(c.get("start")))
            e = resolve(uni, str(c.get("end")))
            if s is None:
                raise InputError(f"unknown contract location: {c.get('start')}")
            if e is None:
                raise InputError(f"unknown contract location: {c.get('end')}")
            reward = _dec(c.get("reward", 0) or 0, "reward",
                          allow_negative=True)
            coll = _dec(c.get("collateral", 0) or 0, "collateral")
            value = c.get("actual_value")
            value = coll if value is None else _dec(value, "actual_value")
            out.append({
                "id": n,
                "issuer": str(c.get("issuer", "")),
                "start": s, "end": e,
                "m3": float(_dec(c.get("m3", 0) or 0, "m3")),
                "reward": reward, "rewardf": float(reward),
                "collateral": coll, "value": float(value),
            })
    return out


# ------------------------------------------------------------------ helpers

def bank(d, places=2):
    q = Decimal(1).scaleb(-places)
    return Decimal(d).quantize(q, rounding=ROUND_HALF_EVEN)


def fmt_m(d):
    return f"{bank(Decimal(d) / Decimal(1_000_000))}M"


def to_dec(x):
    return x if isinstance(x, Decimal) else Decimal(repr(float(x)))


# ------------------------------------------------------------------ solver

class ShipPlanner:
    def __init__(self, uni, ship, base, contracts, max_value):
        self.uni = uni
        self.ship = ship
        self.base = base
        self.router = Router(uni, ship)
        self.max_value = max_value  # max isk in hold (None: unlimited)
        self.legs = {}
        self.cs = contracts

    def leg(self, a, b):
        """(time, jumps, path) between two locations; None if unreachable."""
        ka, kb = _loc_key(a), _loc_key(b)
        if ka == kb:
            return 0.0, 0, []
        key = (ka, kb)
        if key not in self.legs:
            path, t = self.router.route(a, b)
            self.legs[key] = None if path is None else (t, len(path) - 1, path)
        return self.legs[key]

    def feasible(self, c):
        # empty or loss-making contracts are never worth hauling
        if c["m3"] <= EPS or c["rewardf"] < 0:
            return False
        if c["m3"] > self.ship["cargo"] + EPS:
            return False
        if self.max_value is not None and c["value"] > self.max_value + EPS:
            return False
        for a, b in ((self.base, c["start"]), (c["start"], c["end"]),
                     (c["end"], self.base)):
            if self.leg(a, b) is None:
                return False
        return True

    # events: (contract index, 0 = pickup / 1 = delivery)
    def _ev_loc(self, ev):
        c = self.cs[ev[0]]
        return c["start"] if ev[1] == 0 else c["end"]

    def evaluate(self, seq):
        """(time to last stop, total time, jumps total) of an event sequence;
        None if infeasible."""
        move = self.ship["move"]
        cur = self.base
        t = 0.0
        jumps = 0
        hold = 0.0
        value = 0.0
        last = None  # location key of the previous cargo action
        for ev in seq:
            loc = self._ev_loc(ev)
            lg = self.leg(cur, loc)
            if lg is None:
                return None
            t += lg[0]
            jumps += lg[1]
            cur = loc
            k = _loc_key(loc)
            if k != last:
                t += move  # one cargo move per stop
            last = k
            c = self.cs[ev[0]]
            if ev[1] == 0:
                hold += c["m3"]
                value += c["value"]
                if hold > self.ship["cargo"] + EPS:
                    return None
                if self.max_value is not None and value > self.max_value + EPS:
                    return None
            else:
                hold -= c["m3"]
                value -= c["value"]
        lg = self.leg(cur, self.base)
        if lg is None:
            return None
        return t, t + lg[0], jumps + lg[1]

    def _key(self, seq):
        ev = self.evaluate(seq)
        if ev is None:
            return None
        return (round(ev[1], 6), ev[2], [self.cs[i]["id"] * 2 + k
                                        for i, k in seq])

    def tour(self, subset):
        """Best event sequence for the given contract indices."""
        subset = sorted(subset)
        if not subset:
            return []
        if len(subset) <= EXACT_MAX:
            seq = self._exact(subset)
            if seq is not None:
                return seq
        return self._heuristic(subset)

    def _exact(self, subset):
        n = len(subset)
        cap = self.ship["cargo"]
        move = self.ship["move"]
        start_state = (None, (0,) * n)
        best = {start_state: (0.0, 0)}
        prev = {start_state: None}
        heap = [(0.0, 0, (), start_state)]
        goal = None
        while heap:
            t, j, path_key, state = heapq.heappop(heap)
            if best.get(state) != (t, j):
                continue
            loc_i, st = state
            if all(s == 2 for s in st):
                cur = self.base if loc_i is None else self._ev_loc(loc_i)
                lg = self.leg(cur, self.base)
                if lg is None:
                    continue
                cand = (round(t + lg[0], 6), j + lg[1], path_key, state)
                if goal is None or cand < goal:
                    goal = cand
                continue
            if goal is not None and round(t, 6) > goal[0]:
                break
            cur = self.base if loc_i is None else self._ev_loc(loc_i)
            hold = sum(self.cs[subset[k]]["m3"] for k in range(n) if st[k] == 1)
            val = sum(self.cs[subset[k]]["value"] for k in range(n)
                      if st[k] == 1)
            for k in range(n):
                if st[k] == 2:
                    continue
                ci = subset[k]
                c = self.cs[ci]
                if st[k] == 0:
                    if hold + c["m3"] > cap + EPS:
                        continue
                    if (self.max_value is not None
                            and val + c["value"] > self.max_value + EPS):
                        continue
                    ev = (ci, 0)
                else:
                    ev = (ci, 1)
                lg = self.leg(cur, self._ev_loc(ev))
                if lg is None:
                    continue
                nst = list(st)
                nst[k] += 1
                ns = (ev, tuple(nst))
                same = (loc_i is not None and _loc_key(cur)
                        == _loc_key(self._ev_loc(ev)))
                nt = t + lg[0] + (0.0 if same else move)
                nj = j + lg[1]
                old = best.get(ns)
                if old is None or (round(nt, 6), nj) < (round(old[0], 6),
                                                         old[1]):
                    best[ns] = (nt, nj)
                    prev[ns] = state
                    heapq.heappush(heap, (nt, nj, path_key + (
                        c["id"] * 2 + ev[1],), ns))
        if goal is None:
            return None
        seq = []
        state = goal[3]
        while state is not None and state[0] is not None:
            seq.append(state[0])
            state = prev[state]
        return seq[::-1]

    def _heuristic(self, subset):
        seq = []
        for ci in sorted(subset, key=lambda i: (-self.cs[i]["rewardf"],
                                                self.cs[i]["id"])):
            best_k, best_seq = None, None
            for a in range(len(seq) + 1):
                for b in range(a + 1, len(seq) + 2):
                    cand = seq[:a] + [(ci, 0)] + seq[a:]
                    cand = cand[:b] + [(ci, 1)] + cand[b:]
                    k = self._key(cand)
                    if k is not None and (best_k is None or k < best_k):
                        best_k, best_seq = k, cand
            if best_seq is not None:
                seq = best_seq
        return seq


def _ordering(cs, i):
    # equal profitability: alphabetical issuer first, then file order
    return (-cs[i]["rewardf"], cs[i]["issuer"], cs[i]["id"])


def select(sp, cands, min_ipj, max_time_s):
    """Choose contracts for one ship. Returns (subset, seq, stats)."""
    cs = sp.cs
    chosen = sorted(cands, key=lambda i: _ordering(cs, i))
    cache = {}

    def run(sub):
        key = tuple(sorted(sub))
        if key not in cache:
            seq = sp.tour(key)
            cache[key] = (seq, sp.evaluate(seq) if len(seq) == 2 * len(key)
                          else None)
        return cache[key]

    # max time: drop contracts (least profitable first) until it fits
    if max_time_s is not None:
        # greedy build in profitability order
        built = []
        for i in chosen:
            seq, ev = run(built + [i])
            if ev is not None and ev[0] <= max_time_s + 1e-6:
                built.append(i)
        chosen = sorted(built, key=lambda i: _ordering(cs, i))

    while True:
        if not chosen:
            return [], [], None
        seq, ev = run(chosen)
        if ev is None:
            chosen = chosen[:-1]
            continue
        if min_ipj is None:
            break
        worst = None
        for i in chosen:
            rest = [x for x in chosen if x != i]
            _, ev2 = run(rest) if rest else ([], (0.0, 0.0, 0))
            extra = ev[2] - (ev2[2] if ev2 is not None else 0)
            ipj = math.inf if extra <= 0 else cs[i]["rewardf"] / extra
            if ipj + 1e-9 < min_ipj:
                k = (ipj, tuple(-ord(ch) for ch in cs[i]["issuer"]), -cs[i]["id"])
                if worst is None or k < worst[0]:
                    worst = (k, i)
        if worst is None:
            break
        chosen = [x for x in chosen if x != worst[1]]
    return chosen, seq, ev


# ------------------------------------------------------------------ output

def normalize(cs, seq):
    """Order the actions done at one stop deterministically: deliveries
    first, then pickups by contract id (a contract picked up and delivered
    at the same stop is delivered right after its pickup). Travel time and
    jumps are unchanged since the location does not change."""
    out = []
    i = 0
    while i < len(seq):
        loc = _loc_key(cs[seq[i][0]]["start"] if seq[i][1] == 0
                       else cs[seq[i][0]]["end"])
        j = i
        while j < len(seq) and _loc_key(
                cs[seq[j][0]]["start"] if seq[j][1] == 0
                else cs[seq[j][0]]["end"]) == loc:
            j += 1
        run = seq[i:j]
        loaded = {ci for ci, k in run if k == 0}
        unl = sorted((ci for ci, k in run if k == 1 and ci not in loaded),
                     key=lambda ci: cs[ci]["id"])
        out.extend((ci, 1) for ci in unl)
        for ci in sorted(loaded, key=lambda ci: cs[ci]["id"]):
            out.append((ci, 0))
            if (ci, 1) in run:
                out.append((ci, 1))
        i = j
    return out


def render(sp, ship, base, seq):
    uni = sp.uni
    cs = sp.cs
    out = [f"SHIP: {ship['name']}", f"START: {base['name']}"]
    cur = base
    jumps_since = {}
    total_jumps = 0

    def go(a, b):
        nonlocal total_jumps
        lg = sp.leg(a, b)
        if lg[0] == 0 and not lg[2]:
            return
        t, j, path = lg
        total_jumps += j
        for i in jumps_since:
            jumps_since[i] += j
        if a["kind"] == "station":
            out.append("UNDOCK")
        if len(path) > 1:
            out.append("GO: " + " -> ".join(uni.fmt_system(s) for s in path))
        if b["kind"] == "station":
            out.append(f"DOCK: {b['name']}")

    for ci, kind in seq:
        c = cs[ci]
        loc = c["start"] if kind == 0 else c["end"]
        go(cur, loc)
        cur = loc
        if kind == 0:
            jumps_since[ci] = 0
            out.append(f"LOAD {c['issuer']} (id={c['id']}): "
                       f"{fmt_m(c['reward'])} ISK | {fmt_m3(c['m3'])}")
        else:
            out.append(f"UNLOAD {c['issuer']} (id={c['id']}): "
                       f"{jumps_since.pop(ci)} Jumps | {fmt_m3(c['m3'])}")
    go(cur, base)
    return out


def run_contracts(args):
    try:
        uni = Universe(args.sde)
        base = resolve(uni, args.start)
        if base is None:
            raise InputError(f"unknown start location: {args.start}")
        ships, min_ipj, max_ipe = load_contract_config(args.config)
        cs = load_contracts(args.contracts, uni)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    max_time_s = None if args.max_time is None else args.max_time * 60.0

    best = None
    for ship in ships:
        max_value = None
        if max_ipe is not None and ship["type"] != "blockade runner":
            max_value = max_ipe * ship["ehp"]
        sp = ShipPlanner(uni, ship, base, cs, max_value)
        cands = [i for i in range(len(cs)) if sp.feasible(cs[i])]
        chosen, seq, ev = select(sp, cands, min_ipj, max_time_s)
        if not chosen:
            continue
        profit = sum((cs[i]["reward"] for i in chosen), Decimal(0))
        ehp = ship["ehp"] if ship["type"] != "blockade runner" else math.inf
        key = (-profit, round(ev[1], 6), -ehp, ship["name"])
        if best is None or key < best[0]:
            best = (key, sp, ship, chosen, seq, ev, profit)

    if best is None:
        print("No Good Contracts")
        return 0
    _, sp, ship, chosen, seq, ev, profit = best
    total_time = ev[1]
    jumps = ev[2]
    hours = total_time / 3600.0
    iph = None if hours <= 0 else to_dec(profit) / to_dec(hours)
    if (args.target_iph is not None and iph is not None
            and iph < to_dec(args.target_iph) * 1_000_000):
        print("No Good Contracts")
        return 0
    m3 = sum(cs[i]["m3"] for i in chosen)
    out = render(sp, ship, base, normalize(cs, seq))
    out.append(f"DONE: {format_duration(total_time)}")
    out.append(f"MOVED: {fmt_m3(m3)}")
    out.append(f"NUM CONTRACTS: {len(chosen)}")
    out.append(f"PROFIT: {fmt_m(profit)}")
    isk_m3 = to_dec(profit) / to_dec(m3) if m3 > EPS else Decimal(0)
    out.append(f"ISK/M3: {bank(isk_m3)}")
    ipj = profit / Decimal(jumps) if jumps > 0 else profit
    out.append(f"ISK/Jump: {fmt_m(ipj)}")
    out.append(f"ISK/Hour: {fmt_m(iph if iph is not None else Decimal(0))}")
    print("\n".join(out))
    return 0
