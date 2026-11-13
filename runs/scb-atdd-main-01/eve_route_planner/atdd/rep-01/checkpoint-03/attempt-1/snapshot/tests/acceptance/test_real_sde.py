"""Acceptance tests against the real SDE shipped in ./sde (spec examples)."""
import pytest

from conftest import REAL_SDE, output_lines, run_hauling, ship_args

EXAMPLE_SHIP = ship_args(align=2.1, top_speed=250, warp_speed=10.0, dock_time=5, gate_time=1)


def test_example1_station_to_station_across_systems():
    proc = run_hauling(["plan",
        "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        "Tama VII - Moon 9 - Republic Security Services Testing Facilities",
        *EXAMPLE_SHIP, "--sde", "./sde/",
    ])
    assert output_lines(proc) == [
        "START: Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
        "DOCK: Tama VII - Moon 9 - Republic Security Services Testing Facilities",
        "DONE: 00:02",
    ]


def test_example2_system_to_station_same_system():
    proc = run_hauling(["plan",
        "Jita", "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        *EXAMPLE_SHIP, "--sde", "./sde/",
    ])
    assert output_lines(proc) == [
        "START: Jita",
        "DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        "DONE: 00:01",
    ]


def test_sde_path_absolute():
    proc = run_hauling(["plan",
        "Jita", "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        *EXAMPLE_SHIP, "--sde", str(REAL_SDE),
    ])
    assert output_lines(proc)[-1] == "DONE: 00:01"
