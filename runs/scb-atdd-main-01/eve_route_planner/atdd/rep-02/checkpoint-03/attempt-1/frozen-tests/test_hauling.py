"""Acceptance tests for `python hauling.py <start> <end> ...` route planning.

Expected times were derived from the warp model in the specification
(align is ceiled to whole seconds; DONE is rounded up to the whole minute).
Parameters are chosen so totals sit clearly inside a minute.
"""
import pytest

from conftest import build_sde, link, output_lines, run_hauling


# ---------------------------------------------------------------------------
# Examples from the specification (real SDE)
# ---------------------------------------------------------------------------

def test_example_station_to_station_multi_jump(real_sde):
    res = run_hauling(
        "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        "Tama VII - Moon 9 - Republic Security Services Testing Facilities",
        align=2.1, top_speed=250, warp_speed=10.0, dock_time=5, gate_time=1,
        sde=real_sde,
    )
    assert output_lines(res) == [
        "START: Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
        "DOCK: Tama VII - Moon 9 - Republic Security Services Testing Facilities",
        "DONE: 00:02",
    ]


def test_example_system_to_station_same_system(real_sde):
    res = run_hauling(
        "Jita", "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        align=2.1, top_speed=250, warp_speed=10.0, dock_time=5, gate_time=1,
        sde=real_sde,
    )
    assert output_lines(res) == [
        "START: Jita",
        "DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        "DONE: 00:01",
    ]


# ---------------------------------------------------------------------------
# Synthetic universes
# ---------------------------------------------------------------------------

@pytest.fixture
def same_system_sde(tmp_path):
    systems = [(30000001, "Ansol", 0.9), (30000002, "Bensol", 0.8)]
    gates = {}
    link(gates, "Ansol", "Bensol", (5, 5, 0), (0, 0, 0))
    stations = [
        (60000001, "Ansol", "Ansol I - Alpha Station", (0, 0, 0)),
        (60000002, "Ansol", "Ansol II - Beta Station", (50, 0, 0)),
    ]
    return build_sde(tmp_path / "sde", systems, gates, stations)


def test_station_to_station_same_system(same_system_sde):
    # undock 10 + align ceil(2.1)=3 + warp 50 AU (~46.1 s) + dock 10 = 69.1 s
    res = run_hauling("Ansol I - Alpha Station", "Ansol II - Beta Station",
                      align=2.1, top_speed=200, warp_speed=3.0, dock_time=10,
                      gate_time=5, sde=same_system_sde)
    assert output_lines(res) == [
        "START: Ansol I - Alpha Station",
        "UNDOCK",
        "DOCK: Ansol II - Beta Station",
        "DONE: 00:02",
    ]


@pytest.fixture
def hub_sde(tmp_path):
    # Neighbor IDs are in the reverse of lexicographic name order.
    systems = [
        (30000001, "Zulu", 0.5),
        (30000002, "Bravo", 0.5),
        (30000003, "Alpha", 0.5),
        (30000010, "Hub", 0.7),
    ]
    gates = {}
    link(gates, "Hub", "Alpha", (300, 0, 0), (0, 0, 0))
    link(gates, "Hub", "Bravo", (1, 0, 0), (0, 0, 0))
    link(gates, "Hub", "Zulu", (0, 1, 0), (0, 0, 0))
    stations = [(60000010, "Hub", "Hub I - Central Station", (0, 0, 0))]
    return build_sde(tmp_path / "sde", systems, gates, stations)


def test_system_start_uses_lexicographically_first_gate(hub_sde):
    # Pilot starts at the "Alpha" gate, 300 AU from the station:
    # align 3 + warp 300 AU (~129.5 s) + dock 10 = 142.5 s -> 00:03
    # (starting at Bravo/Zulu gates would give 00:01)
    res = run_hauling("Hub", "Hub I - Central Station", align=3, top_speed=200,
                      warp_speed=3.0, dock_time=10, gate_time=5, sde=hub_sde)
    assert output_lines(res) == [
        "START: Hub",
        "DOCK: Hub I - Central Station",
        "DONE: 00:03",
    ]


@pytest.fixture
def chain_sde(tmp_path):
    systems = [
        (30000101, "Origa", 0.9),
        (30000102, "Pell", 0.5),
        (30000103, "Quen", 0.3),
        (30000104, "Rist", 0.1),
        (30000105, "Sorn", -0.2),
    ]
    gates = {}
    link(gates, "Origa", "Pell", (40, 0, 0), (0, 0, 0))
    link(gates, "Pell", "Quen", (0, 35, 0), (0, 0, 0))
    link(gates, "Quen", "Rist", (20, 20, 0), (0, 0, 0))
    link(gates, "Rist", "Sorn", (0, 0, 45), (0, 0, 0))
    stations = [(60000101, "Origa", "Origa I - Home Station", (0, 0, 0))]
    return build_sde(tmp_path / "sde", systems, gates, stations)


def test_station_to_system_chain_with_align_ceiling(chain_sde):
    # undock 10 + 4 * (align ceil(1.01)=2 + warp) + 4 * gate 14 = 241.3 s -> 00:05
    # (without ceiling the align it would be 237.3 s -> 00:04)
    res = run_hauling("Origa I - Home Station", "Sorn", align=1.01, top_speed=200,
                      warp_speed=3.0, dock_time=10, gate_time=14, sde=chain_sde)
    assert output_lines(res) == [
        "START: Origa I - Home Station",
        "UNDOCK",
        "GO: Origa (0.9) -> Pell (0.5) -> Quen (0.3) -> Rist (0.1) -> Sorn (-0.2)",
        "DONE: 00:05",
    ]


def test_system_to_system_starting_on_route_gate(chain_sde):
    # Starts at the Pell gate in Origa: gate 30 + align 3 + warp 35 AU + gate 30
    # = ~104.1 s -> 00:02
    res = run_hauling("Origa", "Quen", align=3, top_speed=200, warp_speed=3.0,
                      dock_time=10, gate_time=30, sde=chain_sde)
    assert output_lines(res) == [
        "START: Origa",
        "GO: Origa (0.9) -> Pell (0.5) -> Quen (0.3)",
        "DONE: 00:02",
    ]


@pytest.fixture
def two_routes_sde(tmp_path):
    systems = [
        (30000201, "Amber", 0.9),
        (30000202, "Birch", 0.8),
        (30000203, "Cedar", 0.7),
        (30000204, "Cove", 0.6),
        (30000205, "Dusk", 0.5),
    ]
    gates = {}
    # Short in jumps but Birch's gates are 3000 AU apart.
    link(gates, "Amber", "Birch", (1, 0, 0), (0, 0, 0))
    link(gates, "Birch", "Dusk", (3000, 0, 0), (0, 0, 0))
    # One more jump but tiny warps.
    link(gates, "Amber", "Cedar", (0, 10, 0), (0, 0, 0))
    link(gates, "Cedar", "Cove", (10, 0, 0), (0, 0, 0))
    link(gates, "Cove", "Dusk", (10, 0, 0), (5, 5, 0))
    stations = [
        (60000201, "Amber", "Amber I - Start Station", (0, 0, 0)),
        (60000205, "Dusk", "Dusk I - Final Station", (0, 0, 1)),
    ]
    return build_sde(tmp_path / "sde", systems, gates, stations)


def test_route_minimizes_time_not_jumps(two_routes_sde):
    # Via Cedar/Cove: ~165.3 s -> 00:03. Via Birch: ~1118 s.
    res = run_hauling("Amber I - Start Station", "Dusk I - Final Station", align=3,
                      top_speed=200, warp_speed=3.0, dock_time=10, gate_time=1,
                      sde=two_routes_sde)
    assert output_lines(res) == [
        "START: Amber I - Start Station",
        "UNDOCK",
        "GO: Amber (0.9) -> Cedar (0.7) -> Cove (0.6) -> Dusk (0.5)",
        "DOCK: Dusk I - Final Station",
        "DONE: 00:03",
    ]


def _zarzakh_sde(path, fen_names, fen_gate_distance):
    systems = [
        (30000301, "West", 0.5),
        (30000302, "East", 0.5),
        (30100000, "Zarzakh", -1.0),
    ] + [(30000310 + i, n, 0.4) for i, n in enumerate(fen_names)]
    gates = {}
    link(gates, "West", "Zarzakh", (2, 0, 0), (0, 0, 0))
    link(gates, "Zarzakh", "East", (0.5, 0, 0), (0, 0, 0))
    chain = ["West"] + list(fen_names) + ["East"]
    link(gates, "West", chain[1], (0, 2, 0), (0, 0, 0))
    for a, b in zip(chain[1:-1], chain[2:]):
        far = (fen_gate_distance, 0, 0)
        near_b = (3, 0, 0) if b == "East" else (0, 0, 0)
        link(gates, a, b, far, near_b)
    stations = [
        (60000301, "West", "West I - Depot", (0, 0, 0)),
        (60000303, "Zarzakh", "Zarzakh I - Hideout", (0.25, 0, 1)),
    ]
    return build_sde(path, systems, gates, stations)


ZARZAKH_ARGS = dict(align=3, top_speed=200, warp_speed=3.0, dock_time=28, gate_time=2)


def test_zarzakh_lock_makes_detour_faster(tmp_path):
    # Through Zarzakh would need a 6h wait; the Fena detour takes ~1097 s.
    sde = _zarzakh_sde(tmp_path / "sde", ["Fena"], 3000)
    res = run_hauling("West I - Depot", "East", sde=sde, **ZARZAKH_ARGS)
    assert output_lines(res) == [
        "START: West I - Depot",
        "UNDOCK",
        "GO: West (0.5) -> Fena (0.4) -> East (0.5)",
        "DONE: 00:19",
    ]


def test_zarzakh_wait_when_faster_overall(tmp_path):
    # Detour takes ~8h23m; waiting out the 6h Zarzakh lock is faster:
    # ~64.9 s to enter Zarzakh + 21600 s lock + exit jump -> 06:02
    sde = _zarzakh_sde(tmp_path / "sde", ["Fena", "Fenb", "Fenc"], 30000)
    res = run_hauling("West I - Depot", "East", sde=sde, **ZARZAKH_ARGS)
    assert output_lines(res) == [
        "START: West I - Depot",
        "UNDOCK",
        "GO: West (0.5) -> Zarzakh (-1.0) -> East (0.5)",
        "DONE: 06:02",
    ]


def test_starting_docked_in_zarzakh_has_no_lock(tmp_path):
    # Not entered via a gate -> free to leave via East immediately:
    # undock 28 + align 3 + warp (~29 s) + gate 2 = ~62.0 s -> 00:02
    sde = _zarzakh_sde(tmp_path / "sde", ["Fena", "Fenb", "Fenc"], 30000)
    res = run_hauling("Zarzakh I - Hideout", "East", sde=sde, **ZARZAKH_ARGS)
    assert output_lines(res) == [
        "START: Zarzakh I - Hideout",
        "UNDOCK",
        "GO: Zarzakh (-1.0) -> East (0.5)",
        "DONE: 00:02",
    ]


# ---------------------------------------------------------------------------
# Argument validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("override", [
    {"align": 0}, {"align": -1}, {"warp_speed": 0}, {"top_speed": -5},
    {"dock_time": 0}, {"gate_time": 0},
])
def test_invalid_arguments_rejected(same_system_sde, override):
    args = dict(align=3, top_speed=200, warp_speed=3.0, dock_time=10, gate_time=5)
    args.update(override)
    res = run_hauling("Ansol I - Alpha Station", "Ansol II - Beta Station",
                      sde=same_system_sde, **args)
    assert res.returncode != 0
    assert "DONE:" not in res.stdout
