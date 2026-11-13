"""Acceptance tests for planning routes to High Security (HS) destinations.

A jump freighter cannot jump into HS.  It jumps to the non-HS "entrance"
system (with a station) closest to the destination, docks at the station
closest to the stargate that leads into HS, undocks and gates to the
destination:

    ...
    JUMP x.xx LY: <entrance> (NK isotopes)
    DOCK: <station in entrance closest to the HS stargate>
    UNDOCK
    GO: <entrance> (0.4) -> <HS 1> (0.8) -> ... -> <destination> (0.9)
    DOCK: <destination station>
    SUMMARY: ...

`--max-extra-gates`/`-gates` allows up to N extra HS gates if that gives a
station closer to the entrance gate.
"""
import re

import pytest

from test_jump_planner import (AHBAZON, JITA, KINO, SHOKAL, TURNUR, ZARZAKH,
                               assert_ok, assert_rejected, lines_of, run)

GO_STEP_RE = re.compile(r"^(.+?) ?\((-?\d\.\d)\)$")
JUMP_RE = re.compile(r"^JUMP (\d+\.\d{2}) LY: (.+) \((\d{1,3}(?:,\d{3})*)K isotopes\)$")

IGNOITTON_GATE_STATION = "Ignoitton V - Moon 13 - Federation Customs Logistic Support"
AHBAZON_GATE_STATION = "Ahbazon VIII - Moon 2 - Carthum Conglomerate Warehouse"
ZATAMAKA_GATE_STATION = "Zatamaka X - Moon 2 - CONCORD Bureau"

JITA_VIA_IGNOITTON = [("Ignoitton", "0.4"), ("Iyen-Oursta", "0.8"),
                      ("Perimeter", "1.0"), ("Jita", "0.9")]
JITA_VIA_AHBAZON = [("Ahbazon", "0.4"), ("Hykkota", "0.8"), ("Ansila", "0.9"),
                    ("Ikuchi", "1.0"), ("Jita", "0.9")]
SHOKAL_VIA_ZATAMAKA = [("Zatamaka", "0.4"), ("Shokal", "0.5")]


def parse_go(line):
    assert line.startswith("GO: "), line
    steps = []
    for part in line[len("GO: "):].split(" -> "):
        m = GO_STEP_RE.match(part.strip())
        assert m, (part, line)
        steps.append((m.group(1).strip(), m.group(2)))
    return steps


def split_route(proc):
    """Return (body_before_return, return_chain, final_dock, summary_lines).

    body_before_return: lines between START and the final UNDOCK that
    precedes the GO line(s) into high sec.
    return_chain: list of (system, security) for the trip into high sec
    (multiple GO lines are chained together)."""
    ls = lines_of(proc)
    assert ls[0].startswith("START: "), ls
    idx = ls.index("SUMMARY:")
    body = ls[1:idx]
    assert body[-1].startswith("DOCK: "), ls
    final_dock = body[-1][len("DOCK: "):]
    j = len(body) - 2
    gos = []
    while j >= 0 and body[j].startswith("GO: "):
        gos.insert(0, body[j])
        j -= 1
    assert gos, f"no GO line before final dock:\n{proc.stdout}"
    assert body[j] == "UNDOCK", ls
    chain = []
    for g in gos:
        steps = parse_go(g)
        if chain:
            assert chain[-1] == steps[0], (chain, steps)
            chain.extend(steps[1:])
        else:
            chain.extend(steps)
    summary = [r.rstrip() for r in proc.stdout.strip().splitlines()]
    summary = summary[summary.index("SUMMARY:") + 1:]
    assert len(summary) == 5, summary
    return body[:j], chain, final_dock, summary


def jumps_of(pre):
    return [JUMP_RE.match(ln) for ln in pre if ln.startswith("JUMP ")]


# ---------------------------------------------------------------------------


def test_highsec_destination_is_accepted_exact_output():
    proc = run(TURNUR, JITA)
    assert_ok(proc)
    pre, chain, dock, summary = split_route(proc)
    assert lines_of(proc)[0] == f"START: {TURNUR}"
    assert pre == [
        "UNDOCK",
        "JUMP 6.47 LY: Ignoitton (65K isotopes)",
        f"DOCK: {IGNOITTON_GATE_STATION}",
    ]
    assert chain == JITA_VIA_IGNOITTON
    assert dock == JITA
    # The gate trip does not count towards jump statistics.
    assert summary == [
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:17",
        "  Isotopes Used: 65K",
        "  Time Waiting: 00:00",
        "  Total LY: 6.47",
    ]


def test_entrance_station_is_closest_to_gate_not_alphabetical():
    # Ignoitton V - Moon 11 sorts first, but Moon 13 is nearer the gate.
    proc = run(TURNUR, JITA)
    assert_ok(proc)
    pre, _, _, _ = split_route(proc)
    assert pre[-1] == f"DOCK: {IGNOITTON_GATE_STATION}"


def test_rounded_highsec_destination_single_gate():
    # Shokal has security 0.4994 which rounds to 0.5 -> high sec.
    proc = run(TURNUR, SHOKAL)
    assert_ok(proc)
    pre, chain, dock, summary = split_route(proc)
    jumps = jumps_of(pre)
    assert all(jumps), pre
    assert jumps[-1].group(2) == "Zatamaka"
    assert pre[-1] == f"DOCK: {ZATAMAKA_GATE_STATION}"
    assert chain == SHOKAL_VIA_ZATAMAKA
    assert dock == SHOKAL
    # Total LY equals the sum of the jumps.
    total = sum(float(m.group(1)) for m in jumps)
    assert abs(float(summary[-1].split(": ")[1]) - total) < 0.05


def test_max_extra_gates_prefers_closer_station():
    # With one extra HS gate allowed, Ahbazon's station sits right next to
    # the Hykkota gate (vs ~51 AU warp in Ignoitton).
    proc = run(TURNUR, JITA, "--max-extra-gates", "1")
    assert_ok(proc)
    pre, chain, dock, summary = split_route(proc)
    jumps = jumps_of(pre)
    assert all(jumps), pre
    assert [m.group(2) for m in jumps] == ["Egghelende", "Ahbazon"]
    assert pre[-1] == f"DOCK: {AHBAZON_GATE_STATION}"
    assert chain == JITA_VIA_AHBAZON
    assert dock == JITA
    assert summary[-1] == "  Total LY: 10.22"


def test_max_extra_gates_short_flag():
    a = run(TURNUR, JITA, "--max-extra-gates", "1")
    b = run(TURNUR, JITA, "-gates", "1")
    assert_ok(a)
    assert_ok(b)
    assert a.stdout == b.stdout


def test_max_extra_gates_zero_matches_default():
    a = run(TURNUR, JITA)
    b = run(TURNUR, JITA, "--max-extra-gates", "0")
    assert_ok(a)
    assert_ok(b)
    assert a.stdout == b.stdout


def test_extra_gates_not_taken_when_station_not_closer():
    # For Shokal the 1-gate entrance (Zatamaka via Shokal gate, ~0.001 AU)
    # is already closer than the 2-gate option (via Keproh, ~4.8 AU), so
    # allowing an extra gate must not change the route.
    a = run(TURNUR, SHOKAL)
    b = run(TURNUR, SHOKAL, "--max-extra-gates", "1")
    assert_ok(a)
    assert_ok(b)
    assert a.stdout == b.stdout
    _, chain, _, _ = split_route(b)
    assert chain == SHOKAL_VIA_ZATAMAKA


def test_highsec_with_cloak_uses_gate_after_undock():
    proc = run(TURNUR, JITA, "--cloak", "--max-extra-gates", "1")
    assert_ok(proc)
    pre, chain, dock, summary = split_route(proc)
    assert pre == [
        "UNDOCK",
        "GO: Turnur (0.4) -> Isbrabata (0.4)",
        "JUMP 9.30 LY: Ahbazon (94K isotopes)",
        f"DOCK: {AHBAZON_GATE_STATION}",
    ]
    assert chain == JITA_VIA_AHBAZON
    assert dock == JITA
    assert summary[-1] == "  Total LY: 9.30"


def test_non_highsec_destination_has_no_return_trip():
    proc = run(TURNUR, AHBAZON)
    assert_ok(proc)
    assert not any(ln.startswith("GO: ") for ln in lines_of(proc))


@pytest.mark.parametrize("end", [KINO, ZARZAKH], ids=["pochven", "zarzakh"])
def test_other_restricted_destinations_still_rejected(end):
    proc = run(TURNUR, end)
    assert_rejected(proc)


def test_highsec_output_is_deterministic():
    a = run(TURNUR, JITA, "-gates", "1")
    b = run(TURNUR, JITA, "-gates", "1")
    assert_ok(a)
    assert a.stdout == b.stdout
