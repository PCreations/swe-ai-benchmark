"""Acceptance tests using small synthetic SDEs with hand-computed timings.

Warp times quoted in comments follow the spec's warp model exactly.
"""
import re

import pytest

from conftest import output_lines, run_hauling, ship_args

ZARZAKH_ID = 30100000


def plan(sde, start, end, **ship):
    return output_lines(run_hauling(["plan", start, end, *ship_args(**ship), "--sde", sde]))


def go_systems(line):
    assert line.startswith("GO: ")
    return [re.sub(r"\s*\([^)]*\)$", "", part) for part in line[4:].split(" -> ")]


# --------------------------------------------------------------------------
# Output structure
# --------------------------------------------------------------------------

def test_station_to_station_same_system_has_no_go_line(sde_builder):
    b = sde_builder.system("Home", 0.5).system("Other", 0.5)
    b.connect("Home", "Other", (0, 0, 0), (0, 0, 0))
    b.station("Home", "Home I - Alpha Station", (1, 0, 0))
    b.station("Home", "Home II - Beta Station", (3, 0, 0))
    sde = b.write()
    # 5 undock + 3 align + warp(2 AU @5) 18.23 + 5 dock = 31.2s
    assert plan(sde, "Home I - Alpha Station", "Home II - Beta Station", warp_speed=5) == [
        "START: Home I - Alpha Station",
        "UNDOCK",
        "DOCK: Home II - Beta Station",
        "DONE: 00:01",
    ]


def test_system_to_adjacent_system_output(sde_builder):
    b = sde_builder.system("Home", 0.5).system("Next", 0.7)
    b.connect("Home", "Next", (0, 0, 0), (0, 0, 0))
    sde = b.write()
    # Starts on the gate to Next: only gate time.
    assert plan(sde, "Home", "Next") == [
        "START: Home",
        "GO: Home (0.5) -> Next (0.7)",
        "DONE: 00:01",
    ]


def test_station_to_system_multi_jump_output(sde_builder):
    b = sde_builder.system("Aaa", 0.9).system("Bbb", 0.4).system("Ccc", 0.1)
    b.connect("Aaa", "Bbb", (1, 0, 0), (0, 0, 0))
    b.connect("Bbb", "Ccc", (2, 0, 0), (0, 0, 0))
    b.station("Aaa", "Aaa I - Station", (0, 0, 0))
    sde = b.write()
    # 5 + 3 + warp(1AU@10) + 1 + 3 + warp(2AU@10) + 1 -> well under a minute
    assert plan(sde, "Aaa I - Station", "Ccc") == [
        "START: Aaa I - Station",
        "UNDOCK",
        "GO: Aaa (0.9) -> Bbb (0.4) -> Ccc (0.1)",
        "DONE: 00:01",
    ]


def test_system_to_system_ending_does_not_dock(sde_builder):
    b = sde_builder.system("Home", 0.5).system("Next", 0.5)
    b.connect("Home", "Next", (0, 0, 0), (0, 0, 0))
    b.station("Next", "Next I - Station", (1, 0, 0))
    sde = b.write()
    lines = plan(sde, "Home", "Next", dock_time=300)
    assert not any(l.startswith("DOCK") for l in lines)
    assert lines[-1] == "DONE: 00:01"


# --------------------------------------------------------------------------
# Start position: gate to the lexicographically first neighbour
# --------------------------------------------------------------------------

def test_system_start_is_at_gate_to_lexicographically_first_neighbour(sde_builder):
    # Zulu has a smaller ID than Alpha, so ID ordering would pick Zulu.
    b = sde_builder.system("Mid", 0.5, 30000010)
    b.system("Zulu", 0.5, 30000020).system("Alpha", 0.5, 30000030)
    b.connect("Mid", "Alpha", (0, 0, 0), (0, 0, 0))
    b.connect("Mid", "Zulu", (10, 0, 0), (0, 0, 0))
    sde = b.write()
    # Pilot sits at the Alpha gate: 10 align + warp(10AU@10)=14.69 + 50 gate = 74.7s
    lines = plan(sde, "Mid", "Zulu", align=10, gate_time=50)
    assert lines == ["START: Mid", "GO: Mid (0.5) -> Zulu (0.5)", "DONE: 00:02"]


def test_system_start_on_gate_needs_no_warp(sde_builder):
    b = sde_builder.system("Mid", 0.5, 30000010)
    b.system("Zulu", 0.5, 30000020).system("Alpha", 0.5, 30000030)
    b.connect("Mid", "Alpha", (0, 0, 0), (0, 0, 0))
    b.connect("Mid", "Zulu", (10, 0, 0), (0, 0, 0))
    sde = b.write()
    # Already at the Alpha gate: only 50s gate time.
    lines = plan(sde, "Mid", "Alpha", align=10, gate_time=50)
    assert lines == ["START: Mid", "GO: Mid (0.5) -> Alpha (0.5)", "DONE: 00:01"]


def test_system_start_to_station_in_same_system(sde_builder):
    b = sde_builder.system("Mid", 0.5).system("Alpha", 0.5).system("Beta", 0.5)
    b.connect("Mid", "Alpha", (0, 0, 0), (0, 0, 0))
    b.connect("Mid", "Beta", (100, 0, 0), (0, 0, 0))
    b.station("Mid", "Mid I - Station", (100, 0, 0))
    sde = b.write()
    # From the Alpha gate: 3 align + warp(100AU@0.5)=366.06 + 5 dock = 374.1s -> 6:15
    lines = plan(sde, "Mid", "Mid I - Station", warp_speed=0.5)
    assert lines == ["START: Mid", "DOCK: Mid I - Station", "DONE: 00:07"]


# --------------------------------------------------------------------------
# Warp model
# --------------------------------------------------------------------------

def _long_warp_sde(b):
    b.system("Home", 0.5).system("Other", 0.5)
    b.connect("Home", "Other", (0, 0, 0), (0, 0, 0))
    b.station("Home", "Home I - Near", (0, 0, 0))
    b.station("Home", "Home II - Far", (100, 0, 0))
    return b.write()


def test_long_warp_with_cruise_phase(sde_builder):
    sde = _long_warp_sde(sde_builder)
    # 21.5*2 + 3 + warp(100AU@0.5, drop 100)=366.06 -> 412.06s -> 6:53
    lines = plan(sde, "Home I - Near", "Home II - Far", warp_speed=0.5, dock_time=21.5)
    assert lines[-1] == "DONE: 00:07"


def test_dropout_speed_depends_on_low_top_speed(sde_builder):
    sde = _long_warp_sde(sde_builder)
    # top speed 20 -> drop 10 m/s: warp=379.88 -> 425.88s -> 7:06
    lines = plan(sde, "Home I - Near", "Home II - Far", warp_speed=0.5,
                 dock_time=21.5, top_speed=20)
    assert lines[-1] == "DONE: 00:08"


def test_dropout_speed_capped_at_100(sde_builder):
    sde = _long_warp_sde(sde_builder)
    # top speed 4000 -> drop min(2000,100)=100: same as top speed 250
    lines = plan(sde, "Home I - Near", "Home II - Far", warp_speed=0.5,
                 dock_time=21.5, top_speed=4000)
    assert lines[-1] == "DONE: 00:07"


def test_short_warp_without_cruise(sde_builder):
    b = sde_builder.system("Home", 0.5).system("Other", 0.5)
    b.connect("Home", "Other", (0, 0, 0), (0, 0, 0))
    b.station("Home", "Home I - A", (0, 0, 0))
    b.station("Home", "Home II - B", (0.5, 0, 0))
    sde = b.write()
    # D=0.5AU < d_min=4AU at 3AU/s: warp=28.03; 14+3+28.03+14 = 59.03s
    lines = plan(sde, "Home I - A", "Home II - B", warp_speed=3, dock_time=14)
    assert lines[-1] == "DONE: 00:01"


def test_long_warp_hours_format(sde_builder):
    b = sde_builder.system("Home", 0.5).system("Other", 0.5)
    b.connect("Home", "Other", (0, 0, 0), (0, 0, 0))
    b.station("Home", "Home I - A", (0, 0, 0))
    b.station("Home", "Home II - B", (40000, 0, 0))
    sde = b.write()
    # warp(40000AU@0.5) = 79,996 cruise + 51.5 + 122.6 = 80,166.06s
    # + 5 + 3 + 5 = 80,179.06s = 22:16:19.06 -> 22:17
    lines = plan(sde, "Home I - A", "Home II - B", warp_speed=0.5)
    assert lines[-1] == "DONE: 22:17"


def test_align_time_is_ceiled(sde_builder):
    b = sde_builder.system("Home", 0.5).system("Other", 0.5)
    b.connect("Home", "Other", (0, 0, 0), (0, 0, 0))
    b.station("Home", "Home I - A", (0, 0, 0))
    b.station("Home", "Home II - B", (2, 0, 0))
    sde = b.write()
    # warp(2AU@5)=18.233; 2*20.58 + ceil(0.1)=1 + 18.233 = 60.39s -> 00:02
    # (without ceiling the align it would be 59.49s -> 00:01)
    lines = plan(sde, "Home I - A", "Home II - B", warp_speed=5, align=0.1, dock_time=20.58)
    assert lines[-1] == "DONE: 00:02"


# --------------------------------------------------------------------------
# Routing optimises time, not jumps
# --------------------------------------------------------------------------

def test_route_minimises_time_not_jumps(sde_builder):
    b = sde_builder
    for n in ("Origin", "Far", "Near1", "Near2", "Goal"):
        b.system(n, 0.5)
    b.connect("Origin", "Far", (1, 0, 0), (0, 0, 0))
    b.connect("Far", "Goal", (5000, 0, 0), (0, 0, 0))
    b.connect("Origin", "Near1", (-1, 0, 0), (0, 0, 0))
    b.connect("Near1", "Near2", (1, 0, 0), (0, 0, 0))
    b.connect("Near2", "Goal", (1, 0, 0), (1, 0, 0))
    b.station("Origin", "Origin I - Station", (0, 0, 0))
    sde = b.write()
    # Near route: 5+3+28.95+1 + 2*(3+28.95+1) = 103.8s -> 00:02
    lines = plan(sde, "Origin I - Station", "Goal", warp_speed=3)
    assert lines == [
        "START: Origin I - Station",
        "UNDOCK",
        "GO: Origin (0.5) -> Near1 (0.5) -> Near2 (0.5) -> Goal (0.5)",
        "DONE: 00:02",
    ]


# --------------------------------------------------------------------------
# Zarzakh gate lock
# --------------------------------------------------------------------------

def _zarzakh_sde(b, with_detour=False):
    b.system("Alpha", 0.5).system("Bravo", 0.5).system("Zarzakh", -1.0, ZARZAKH_ID)
    if with_detour:
        b.system("Charlie", 0.5)
        b.connect("Alpha", "Charlie", (0, 0, 0), (0, 0, 0))
        b.connect("Charlie", "Bravo", (1000, 0, 0), (0, 0, 0))
        b.connect("Alpha", "Zarzakh", (1, 0, 0), (0, 0, 0))
    else:
        b.connect("Alpha", "Zarzakh", (0, 0, 0), (0, 0, 0))
    b.connect("Zarzakh", "Bravo", (3, 0, 0), (5, 0, 0))
    b.station("Zarzakh", "Zarzakh - The Deathless Station", (1, 0, 0))
    b.station("Bravo", "Bravo I - Station", (6, 0, 0))
    return b.write()


def test_zarzakh_lock_forces_wait_when_no_alternative(sde_builder):
    sde = _zarzakh_sde(sde_builder)
    # gate 1 -> locked for 6h -> (warp 3+18.56 overlaps the wait) -> gate 1
    # total just over 6h -> 06:01
    lines = plan(sde, "Alpha", "Bravo", warp_speed=5)
    assert lines[0] == "START: Alpha"
    assert go_systems(lines[1]) == ["Alpha", "Zarzakh", "Bravo"]
    assert lines[-1] == "DONE: 06:01"


def test_zarzakh_full_output_format(sde_builder):
    sde = _zarzakh_sde(sde_builder)
    lines = plan(sde, "Alpha", "Bravo", warp_speed=5)
    assert lines == [
        "START: Alpha",
        "GO: Alpha (0.5) -> Zarzakh (-1.0) -> Bravo (0.5)",
        "DONE: 06:01",
    ]


def test_zarzakh_lock_avoided_by_slower_detour(sde_builder):
    sde = _zarzakh_sde(sde_builder, with_detour=True)
    # Start at the Charlie gate (lexicographically before Zarzakh).
    # Detour: 1 + 3 + warp(1000AU@5)=218.0 + 1 = 223.0s -> 00:04
    lines = plan(sde, "Alpha", "Bravo", warp_speed=5)
    assert lines == [
        "START: Alpha",
        "GO: Alpha (0.5) -> Charlie (0.5) -> Bravo (0.5)",
        "DONE: 00:04",
    ]


def test_zarzakh_lock_applies_with_station_destination(sde_builder):
    sde = _zarzakh_sde(sde_builder)
    # Forced 6h wait, then in Bravo: 3 align + warp(1AU@5)=17.68 + 5 dock
    # -> 6h + ~28s (or ~50s if the in-Zarzakh warp does not overlap the wait)
    lines = plan(sde, "Alpha", "Bravo I - Station", warp_speed=5)
    assert lines[0] == "START: Alpha"
    assert go_systems(lines[1]) == ["Alpha", "Zarzakh", "Bravo"]
    assert lines[2] == "DOCK: Bravo I - Station"
    assert lines[3] == "DONE: 06:01"


def test_zarzakh_no_lock_when_starting_docked_in_zarzakh(sde_builder):
    sde = _zarzakh_sde(sde_builder)
    # 5 undock + 3 align + warp(2AU@5)=18.23 + 1 gate = 27.2s
    lines = plan(sde, "Zarzakh - The Deathless Station", "Bravo", warp_speed=5)
    assert lines == [
        "START: Zarzakh - The Deathless Station",
        "UNDOCK",
        "GO: Zarzakh (-1.0) -> Bravo (0.5)",
        "DONE: 00:01",
    ]


def test_zarzakh_no_lock_when_starting_in_zarzakh_system(sde_builder):
    sde = _zarzakh_sde(sde_builder)
    # Starts on the Alpha gate in space (not entered via a gate): no lock.
    # 3 align + warp(3AU@5)=18.56 + 1 gate = 22.6s
    lines = plan(sde, "Zarzakh", "Bravo", warp_speed=5)
    assert lines == [
        "START: Zarzakh",
        "GO: Zarzakh (-1.0) -> Bravo (0.5)",
        "DONE: 00:01",
    ]


def test_zarzakh_lock_applies_entering_from_either_side(sde_builder):
    b = sde_builder
    b.system("Alpha", 0.5).system("Bravo", 0.5).system("Zarzakh", -1.0, ZARZAKH_ID)
    b.connect("Alpha", "Zarzakh", (0, 0, 0), (0, 0, 0))
    b.connect("Zarzakh", "Bravo", (3, 0, 0), (0, 0, 0))
    sde = b.write()
    # Start in Bravo at the Zarzakh gate -> Zarzakh (locked to Bravo gate).
    # Leaving towards Alpha requires waiting out the 6h lock.
    lines = plan(sde, "Bravo", "Alpha", warp_speed=5)
    assert go_systems(lines[1]) == ["Bravo", "Zarzakh", "Alpha"]
    assert lines[-1] == "DONE: 06:01"
