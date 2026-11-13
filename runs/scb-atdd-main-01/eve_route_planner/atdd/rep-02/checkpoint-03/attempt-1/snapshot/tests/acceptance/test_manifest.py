"""Acceptance tests for manifest/config mode:

    python hauling.py <start> <end> --manifest M --config C --ship S --sde DIR

Expected DONE values were derived from the warp model of the previous
checkpoint (align ceiled; DONE rounded up to the minute) plus
dock/undock, gate and one `move_cargo` per LOAD/UNLOAD operation.
Parameters are chosen so totals sit well inside a minute.
"""
import pytest

from conftest import output_lines, run_manifest, write_config, write_manifest
from worlds import chain_world, lowsec_shortcut_world

JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
TAMA = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"
NIYA = "Niyabainen IV - Moon 1 - Caldari Navy Assembly Plant"
JITA_TAMA = ("GO: Jita (0.9) -> Niyabainen (1.0) -> Tunttaras (0.9) -> "
             "Nourvukaiken (0.8) -> Tama (0.3)")
TAMA_JITA = ("GO: Tama (0.3) -> Nourvukaiken (0.8) -> Tunttaras (0.9) -> "
             "Niyabainen (1.0) -> Jita (0.9)")

PROWLER = dict(type="Blockade Runner", align=2.1, top_speed=250, warp_speed=10.0,
               cargo_size=5000)

STD_SHIP = dict(align=3, top_speed=200, warp_speed=3.0)

O = "Origa I - Home Station"
P = "Pell II - Trade Post"
Q = "Quen III - Storage"
R = "Rist IV - Depot"


@pytest.fixture
def prowler_config(tmp_path):
    return write_config(tmp_path / "ships.yaml", {"Prowler": PROWLER},
                        dock=5, gate=1, move_cargo=9)


# ---------------------------------------------------------------------------
# Specification examples (real SDE)
# ---------------------------------------------------------------------------

def test_example_single_trip(real_sde, prowler_config, tmp_path):
    # 110.5 s route (incl. undock/dock) + 2 * 9 s cargo ops = 128.5 s -> 00:03
    man = write_manifest(tmp_path / "manifest.yaml", 5000, [])
    res = run_manifest(JITA, TAMA, real_sde, prowler_config, "Prowler", man)
    assert output_lines(res) == [
        f"START: {JITA}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        JITA_TAMA,
        f"DOCK: {TAMA}",
        "UNLOAD: 5,000.00 m3",
        "DONE: 00:03",
        "MOVED: 5,000.00 m3",
    ]


def test_example_three_trips_with_waypoint(real_sde, prowler_config, tmp_path):
    # 49.7 + 89.0 + 4 * 110.5 + 7 * 9 = ~643.7 s -> 00:11
    man = write_manifest(tmp_path / "manifest.yaml", 12500, [(NIYA, 2500)])
    res = run_manifest(JITA, TAMA, real_sde, prowler_config, "Prowler", man)
    full_trip = [
        "UNDOCK",
        TAMA_JITA,
        f"DOCK: {JITA}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        JITA_TAMA,
        f"DOCK: {TAMA}",
        "UNLOAD: 5,000.00 m3",
    ]
    assert output_lines(res) == [
        f"START: {JITA}",
        "LOAD: 2,500.00 m3",
        "UNDOCK",
        "GO: Jita (0.9) -> Niyabainen (1.0)",
        f"DOCK: {NIYA}",
        "LOAD: 2,500.00 m3",
        "UNDOCK",
        "GO: Niyabainen (1.0) -> Tunttaras (0.9) -> Nourvukaiken (0.8) -> Tama (0.3)",
        f"DOCK: {TAMA}",
        "UNLOAD: 5,000.00 m3",
        "[--- TRIP 2 ---]",
        *full_trip,
        "[--- TRIP 3 ---]",
        *full_trip,
        "DONE: 00:11",
        "MOVED: 15,000.00 m3",
    ]


# ---------------------------------------------------------------------------
# Synthetic universes
# ---------------------------------------------------------------------------

@pytest.fixture
def chain_sde(tmp_path):
    return chain_world(tmp_path / "sde")


def _config(tmp_path, ship_type="Blockade Runner", cargo_size=5000, **times):
    ship = dict(STD_SHIP, type=ship_type, cargo_size=cargo_size)
    return write_config(tmp_path / "ships.yaml", {"Hauler": ship}, **times)


def test_no_manifest_means_no_cargo(chain_sde, tmp_path):
    # 182.9 s + extra 2 * 10 s dock/undock (dock=20) = 202.9 s -> 00:04
    cfg = _config(tmp_path, dock=20, gate=5, move_cargo=15)
    res = run_manifest(O, R, chain_sde, cfg, "Hauler")
    assert output_lines(res) == [
        f"START: {O}",
        "UNDOCK",
        "GO: Origa (0.9) -> Pell (0.8) -> Quen (0.7) -> Rist (0.6)",
        f"DOCK: {R}",
        "DONE: 00:04",
    ]


def test_waypoints_in_single_trip_null_start_cargo(chain_sde, tmp_path):
    # 98.3 + 96.9 + 95.3 + 3 * 15 = ~335.5 s -> 00:06
    cfg = _config(tmp_path, cargo_size=10000, dock=10, gate=5, move_cargo=15)
    man = write_manifest(tmp_path / "manifest.yaml", None, [(P, 1000), (Q, 2500.5)])
    res = run_manifest(O, R, chain_sde, cfg, "Hauler", man)
    assert output_lines(res) == [
        f"START: {O}",
        "UNDOCK",
        "GO: Origa (0.9) -> Pell (0.8)",
        f"DOCK: {P}",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
        "GO: Pell (0.8) -> Quen (0.7)",
        f"DOCK: {Q}",
        "LOAD: 2,500.50 m3",
        "UNDOCK",
        "GO: Quen (0.7) -> Rist (0.6)",
        f"DOCK: {R}",
        "UNLOAD: 3,500.50 m3",
        "DONE: 00:06",
        "MOVED: 3,500.50 m3",
    ]


def test_start_cargo_split_into_full_trips(chain_sde, tmp_path):
    # 3 * 98.3 + 4 * 20 = ~374.8 s -> 00:07
    cfg = _config(tmp_path, cargo_size=5000, dock=10, gate=5, move_cargo=20)
    man = write_manifest(tmp_path / "manifest.yaml", 10000, [])
    res = run_manifest(O, P, chain_sde, cfg, "Hauler", man)
    assert output_lines(res) == [
        f"START: {O}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        "GO: Origa (0.9) -> Pell (0.8)",
        f"DOCK: {P}",
        "UNLOAD: 5,000.00 m3",
        "[--- TRIP 2 ---]",
        "UNDOCK",
        "GO: Pell (0.8) -> Origa (0.9)",
        f"DOCK: {O}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        "GO: Origa (0.9) -> Pell (0.8)",
        f"DOCK: {P}",
        "UNLOAD: 5,000.00 m3",
        "DONE: 00:07",
        "MOVED: 10,000.00 m3",
    ]


def test_large_amounts_use_thousands_separators(chain_sde, tmp_path):
    # 98.3 + 2 * 15 = ~128.3 s -> 00:03
    cfg = _config(tmp_path, cargo_size=2000000, dock=10, gate=5, move_cargo=15)
    man = write_manifest(tmp_path / "manifest.yaml", 1234567.5, [])
    res = run_manifest(O, P, chain_sde, cfg, "Hauler", man)
    assert output_lines(res) == [
        f"START: {O}",
        "LOAD: 1,234,567.50 m3",
        "UNDOCK",
        "GO: Origa (0.9) -> Pell (0.8)",
        f"DOCK: {P}",
        "UNLOAD: 1,234,567.50 m3",
        "DONE: 00:03",
        "MOVED: 1,234,567.50 m3",
    ]


# ---------------------------------------------------------------------------
# Freighters and security
# ---------------------------------------------------------------------------

def test_non_freighter_takes_lowsec_shortcut(tmp_path):
    # 126.8 + 2 * 15 = ~156.8 s -> 00:03
    sde = lowsec_shortcut_world(tmp_path / "sde")
    cfg = _config(tmp_path, ship_type="Deep Space Transport", dock=10, gate=5,
                  move_cargo=15)
    man = write_manifest(tmp_path / "manifest.yaml", 1000, [])
    res = run_manifest("Amber I - Port", "Dusk I - Port", sde, cfg, "Hauler", man)
    assert output_lines(res) == [
        "START: Amber I - Port",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
        "GO: Amber (0.9) -> Lowe (0.3) -> Dusk (0.8)",
        "DOCK: Dusk I - Port",
        "UNLOAD: 1,000.00 m3",
        "DONE: 00:03",
        "MOVED: 1,000.00 m3",
    ]


def test_freighter_avoids_lowsec_when_highsec_route_exists(tmp_path):
    # 225.1 + 2 * 15 = ~255.1 s -> 00:05
    sde = lowsec_shortcut_world(tmp_path / "sde")
    cfg = _config(tmp_path, ship_type="Freighter", dock=10, gate=5, move_cargo=15)
    man = write_manifest(tmp_path / "manifest.yaml", 1000, [])
    res = run_manifest("Amber I - Port", "Dusk I - Port", sde, cfg, "Hauler", man)
    assert output_lines(res) == [
        "START: Amber I - Port",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
        "GO: Amber (0.9) -> Cedar (0.7) -> Cove (0.6) -> Dusk (0.8)",
        "DOCK: Dusk I - Port",
        "UNLOAD: 1,000.00 m3",
        "DONE: 00:05",
        "MOVED: 1,000.00 m3",
    ]


def test_freighter_uses_lowsec_when_it_is_the_only_route(tmp_path):
    sde = lowsec_shortcut_world(tmp_path / "sde", with_highsec_detour=False)
    cfg = _config(tmp_path, ship_type="Freighter", dock=10, gate=5, move_cargo=15)
    man = write_manifest(tmp_path / "manifest.yaml", 1000, [])
    res = run_manifest("Amber I - Port", "Dusk I - Port", sde, cfg, "Hauler", man)
    assert output_lines(res) == [
        "START: Amber I - Port",
        "LOAD: 1,000.00 m3",
        "UNDOCK",
        "GO: Amber (0.9) -> Lowe (0.3) -> Dusk (0.8)",
        "DOCK: Dusk I - Port",
        "UNLOAD: 1,000.00 m3",
        "DONE: 00:03",
        "MOVED: 1,000.00 m3",
    ]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

def test_unknown_ship_is_rejected(chain_sde, tmp_path):
    cfg = _config(tmp_path)
    man = write_manifest(tmp_path / "manifest.yaml", 1000, [])
    res = run_manifest(O, P, chain_sde, cfg, "No Such Ship", man)
    assert res.returncode != 0
    assert "DONE:" not in res.stdout
