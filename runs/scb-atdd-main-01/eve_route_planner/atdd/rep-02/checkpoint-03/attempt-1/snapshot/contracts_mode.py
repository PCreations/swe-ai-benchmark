"""Contract hauling planner.

    python hauling.py contracts <start> <contracts.jsonl> --config C --sde DIR
        [--target-iph F] [--max-time MIN]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from decimal import ROUND_HALF_EVEN, Decimal
from types import SimpleNamespace

from hauling import Universe, format_security
from manifest_mode import SHIP_TYPES, InputError, Router, _number, _read_yaml, fmt_m3

EPS = 1e-9
DEFAULT_EHP = {"Deep Space Transport": 60_000.0, "Freighter": 300_000.0,
               "Blockade Runner": 0.0}


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------

def _ship(name, ship, times):
    if not isinstance(ship, dict):
        raise InputError(f"ship {name}: must be a mapping")
    stype = ship.get("type")
    if stype not in SHIP_TYPES:
        raise InputError(f"ship {name}: invalid type {stype!r}")
    ehp = ship.get("ehp")
    ehp = DEFAULT_EHP[stype] if ehp is None else _number(ehp, f"ship {name} ehp")
    return SimpleNamespace(
        name=name,
        type=stype,
        align=_number(ship.get("align"), f"ship {name} align", strict=True),
        top_speed=_number(ship.get("top_speed"), f"ship {name} top_speed"),
        warp_speed=_number(ship.get("warp_speed"), f"ship {name} warp_speed", strict=True),
        cargo_size=_number(ship.get("cargo_size"), f"ship {name} cargo_size"),
        ehp=ehp,
        dock=times.dock,
        gate=times.gate,
        move_cargo=times.move_cargo,
    )


def load_config(path):
    data = _read_yaml(path, "config")
    if not isinstance(data, dict):
        raise InputError("config must be a mapping")
    ships = data.get("ships")
    if not isinstance(ships, dict) or not ships:
        raise InputError("config is missing 'ships'")
    times = data.get("times")
    if not isinstance(times, dict):
        raise InputError("config is missing 'times'")
    t = SimpleNamespace(
        dock=_number(times.get("dock"), "dock", strict=True),
        gate=_number(times.get("gate"), "gate", strict=True),
        move_cargo=_number(times.get("move_cargo"), "move_cargo", strict=True),
    )
    out = [_ship(str(n), s, t) for n, s in ships.items()]
    min_ipj = _number(data.get("min_isk_per_jump"), "min_isk_per_jump", allow_none=True)
    max_ipe = _number(data.get("max_isk_per_ehp"), "max_isk_per_ehp", allow_none=True)
    return out, min_ipj, max_ipe


def load_contracts(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        raise InputError(f"cannot read contracts file: {exc}")
    out = []
    cid = 0
    for n, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        cid += 1
        try:
            d = json.loads(line)
        except ValueError as exc:
            raise InputError(f"contracts line {n}: invalid JSON: {exc}")
        if not isinstance(d, dict):
            raise InputError(f"contracts line {n}: must be an object")
        for key in ("start", "end"):
            if not isinstance(d.get(key), str):
                raise InputError(f"contracts line {n}: '{key}' must be a string")
        m3 = _number(d.get("m3"), f"contracts line {n} m3")
        reward = _number(d.get("reward"), f"contracts line {n} reward")
        collateral = _number(d.get("collateral", 0), f"contracts line {n} collateral",
                             allow_none=True) or 0.0
        value = _number(d.get("actual_value", 0), f"contracts line {n} actual_value",
                        allow_none=True) or 0.0
        out.append(SimpleNamespace(
            id=cid, start=d["start"], end=d["end"], m3=m3, reward=reward,
            collateral=collateral, value=value, issuer=str(d.get("issuer", "")),
            raw_reward=d.get("reward"),
        ))
    return out


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

class Evaluation:
    __slots__ = ("feasible", "deliver_time", "total_time", "jumps")

    def __init__(self, feasible, deliver_time=0.0, total_time=0.0, jumps=0):
        self.feasible = feasible
        self.deliver_time = deliver_time
        self.total_time = total_time
        self.jumps = jumps


class ContractPlanner:
    def __init__(self, uni, ship, base, min_ipj, max_ipe, max_time):
        self.u = uni
        self.ship = ship
        self.base = base
        self.min_ipj = min_ipj
        self.max_value = None
        if max_ipe is not None and ship.type != "Blockade Runner":
            self.max_value = ship.ehp * max_ipe
        self.max_seconds = None if max_time is None else max_time * 60.0
        self.router = Router(uni, ship)

    def evaluate(self, events):
        """events: list of (location, kind, contract) with kind 'L' or 'U'."""
        t = 0.0
        jumps = 0
        hold = 0.0
        value = 0.0
        loc = self.base
        deliver = 0.0
        try:
            for nxt, kind, c in events:
                if nxt != loc:
                    _, systems, seg, _ = self.router.route(loc, nxt)
                    t += seg
                    jumps += max(len(systems) - 1, 0)
                    loc = nxt
                t += self.ship.move_cargo
                if kind == "L":
                    hold += c.m3
                    value += c.value
                    if hold > self.ship.cargo_size + EPS:
                        return Evaluation(False)
                    if self.max_value is not None and value > self.max_value + EPS:
                        return Evaluation(False)
                else:
                    hold -= c.m3
                    value -= c.value
                    deliver = t
            if self.max_seconds is not None and deliver > self.max_seconds + EPS:
                return Evaluation(False)
            if loc != self.base:
                _, systems, seg, _ = self.router.route(loc, self.base)
                t += seg
                jumps += max(len(systems) - 1, 0)
        except ValueError:
            return Evaluation(False)
        return Evaluation(True, deliver, t, jumps)

    def plan(self, contracts):
        cands = []
        for c in contracts:
            if c.m3 > self.ship.cargo_size + EPS:
                continue
            if self.max_value is not None and c.value > self.max_value + EPS:
                continue
            try:
                self.router.system_of(c.start)
                self.router.system_of(c.end)
            except ValueError:
                continue
            cands.append(c)
        cands.sort(key=lambda c: (-c.reward, c.issuer, c.id))

        events = []
        cur = self.evaluate(events)
        chosen = []
        for c in cands:
            best = None
            n = len(events)
            for i in range(n + 1):
                with_pick = events[:i] + [(c.start, "L", c)] + events[i:]
                for j in range(i + 1, n + 2):
                    trial = with_pick[:j] + [(c.end, "U", c)] + with_pick[j:]
                    ev = self.evaluate(trial)
                    if not ev.feasible:
                        continue
                    key = (round(ev.total_time, 6), round(ev.deliver_time, 6), -i, -j)
                    if best is None or key < best[0]:
                        best = (key, trial, ev)
            if best is None:
                continue
            _, trial, ev = best
            if self.min_ipj is not None:
                added = ev.jumps - (cur.jumps if chosen else 0)
                if c.reward / max(added, 1) < self.min_ipj - EPS:
                    continue
            events, cur = trial, ev
            chosen.append(c)
        if not chosen:
            return None
        return SimpleNamespace(events=events, contracts=chosen, eval=cur,
                               profit=sum(c.reward for c in chosen))


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def _dec(v):
    return Decimal(repr(float(v))) if not isinstance(v, int) else Decimal(v)


def money_m(v):
    q = (_dec(v) / Decimal(1_000_000)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    return f"{q:.2f}M"


def money(v):
    q = _dec(v).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    return f"{q:.2f}"


def render(plan, planner):
    u = planner.u
    router = planner.router
    ship = planner.ship
    base = planner.base
    out = [f"SHIP: {ship.name}", f"START: {base}"]
    loc = base
    held = {}
    total = 0.0
    jumps = 0
    moved = 0.0
    for nxt, kind, c in list(plan.events) + [(base, None, None)]:
        if nxt != loc:
            start_station, systems, seg, docks = router.route(loc, nxt)
            total += seg
            hops = max(len(systems) - 1, 0)
            jumps += hops
            for k in held:
                held[k] += hops
            if start_station and seg > 0:
                out.append("UNDOCK")
            if len(systems) > 1:
                names = [f"{u.system_name[s]} ({format_security(u.security[s])})"
                         for s in systems]
                if out[-1].startswith("GO: ") and out[-1].endswith("-> " + names[0]):
                    out[-1] += " -> " + " -> ".join(names[1:])
                else:
                    out.append("GO: " + " -> ".join(names))
            if docks and seg > 0:
                out.append(f"DOCK: {nxt}")
            loc = nxt
        if kind == "L":
            held[c.id] = 0
            total += ship.move_cargo
            reward = c.raw_reward if isinstance(c.raw_reward, int) else c.reward
            out.append(f"LOAD {c.issuer} (id={c.id}): {money_m(reward)} ISK | "
                       f"{fmt_m3(c.m3)}")
        elif kind == "U":
            total += ship.move_cargo
            moved += c.m3
            out.append(f"UNLOAD {c.issuer} (id={c.id}): {held.pop(c.id)} Jumps | "
                       f"{fmt_m3(c.m3)}")
    minutes = math.ceil(total / 60.0 - 1e-12)
    out.append(f"DONE: {minutes // 60:02d}:{minutes % 60:02d}")
    out.append(f"MOVED: {fmt_m3(moved)}")
    profit = sum(_dec(c.raw_reward if isinstance(c.raw_reward, int) else c.reward)
                 for c in plan.contracts)
    out.append(f"NUM CONTRACTS: {len(plan.contracts)}")
    out.append(f"PROFIT: {money_m(profit)}")
    out.append(f"ISK/M3: {money(profit / _dec(moved)) if moved > EPS else '0.00'}")
    out.append(f"ISK/Jump: {money_m(profit / jumps) if jumps else money_m(profit)}")
    hours = _dec(total) / Decimal(3600)
    out.append(f"ISK/Hour: {money_m(profit / hours) if total > 0 else money_m(0)}")
    return out


def main(argv):
    p = argparse.ArgumentParser(prog="hauling.py contracts",
                                description="Plan a contract hauling run in New Eden.")
    p.add_argument("start")
    p.add_argument("contracts")
    p.add_argument("--config", required=True)
    p.add_argument("--sde", required=True)
    p.add_argument("--target-iph", type=float)
    p.add_argument("--max-time", type=int)
    args = p.parse_args(argv)
    if args.max_time is not None and args.max_time < 0:
        print("error: --max-time must be >= 0", file=sys.stderr)
        return 1

    try:
        ships, min_ipj, max_ipe = load_config(args.config)
        contracts = load_contracts(args.contracts)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        uni = Universe(args.sde)
    except (OSError, KeyError, ValueError) as exc:
        print(f"error: failed to load SDE: {exc}", file=sys.stderr)
        return 1

    if args.start not in uni.system_by_name and args.start not in uni.stations:
        print(f"error: unknown start location: {args.start}", file=sys.stderr)
        return 1

    best = None
    if contracts:
        for ship in ships:
            planner = ContractPlanner(uni, ship, args.start, min_ipj, max_ipe,
                                      args.max_time)
            plan = planner.plan(contracts)
            if plan is None:
                continue
            key = (-plan.profit, round(plan.eval.total_time, 6), -ship.ehp, ship.name)
            if best is None or key < best[0]:
                best = (key, plan, planner)

    if best is None:
        print("No Good Contracts")
        return 0
    _, plan, planner = best
    print("\n".join(render(plan, planner)))
    return 0
