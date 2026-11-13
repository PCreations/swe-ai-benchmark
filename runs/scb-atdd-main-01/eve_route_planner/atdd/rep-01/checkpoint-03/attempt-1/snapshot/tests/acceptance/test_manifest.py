"""Acceptance tests for manifest / config / ship (cargo hauling) mode."""
import re

import pytest

from conftest import output_lines, run_hauling

JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
TAMA = "Tama VII - Moon 9 - Republic Security Services Testing Facilities"
NIYA = "Niyabainen IV - Moon 1 - Caldari Navy Assembly Plant"

JITA_TAMA = ("GO: Jita (0.9) -> Niyabainen (1.0) -> Tunttaras (0.9) -> "
             "Nourvukaiken (0.8) -> Tama (0.3)")
TAMA_JITA = ("GO: Tama (0.3) -> Nourvukaiken (0.8) -> Tunttaras (0.9) -> "
             "Niyabainen (1.0) -> Jita (0.9)")

CONFIG = """\
ships:
  "Prowler":
    type: Blockade Runner
    align: 2.1
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
  "Big Hauler":
    type: Deep Space Transport
    align: 3
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 100000
  "Small Hauler":
    type: Deep Space Transport
    align: 3
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 5000
  "Obelisk":
    type: Freighter
    align: 3
    top_speed: 250
    warp_speed: 10.0
    cargo_size: 100000
times:
  dock: {dock}
  gate: 1
  move_cargo: {move}
"""


def write_config(tmp_path, dock=5, move=10):
    p = tmp_path / "ships.yaml"
    p.write_text(CONFIG.format(dock=dock, move=move))
    return p


def write_manifest(tmp_path, text, name="manifest.yaml"):
    p = tmp_path / name
    p.write_text(text)
    return p


def haul(start, end, sde, config, ship, manifest=None):
    args = ["plan", start, end]
    if manifest is not None:
        args += ["--manifest", manifest]
    args += ["--config", config, "--ship", ship, "--sde", sde]
    return output_lines(run_hauling(args))


def go_systems(line):
    assert line.startswith("GO: "), line
    return [re.sub(r"\s*\([^)]*\)$", "", part) for part in line[4:].split(" -> ")]


def amount(line, prefix):
    m = re.fullmatch(re.escape(prefix) + r": ([\d,]+\.\d\d) m3", line)
    assert m, line
    return float(m.group(1).replace(",", ""))


# --------------------------------------------------------------------------
# Spec examples on the real SDE
# --------------------------------------------------------------------------

def test_spec_example_single_trip(tmp_path):
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, "start_cargo: 5000\nwaypoints: []\n")
    assert haul(JITA, TAMA, "./sde/", cfg, "Prowler", man) == [
        f"START: {JITA}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        JITA_TAMA,
        f"DOCK: {TAMA}",
        "UNLOAD: 5,000.00 m3",
        "DONE: 00:03",
        "MOVED: 5,000.00 m3",
    ]


def test_spec_example_multiple_trips_with_waypoint(tmp_path):
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, (
        "start_cargo: 12500\n"
        "waypoints:\n"
        f"  - name: {NIYA}\n"
        "    cargo: 2500\n"
    ))
    assert haul(JITA, TAMA, "./sde/", cfg, "Prowler", man) == [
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
        "--- TRIP 2 ---",
        "UNDOCK",
        TAMA_JITA,
        f"DOCK: {JITA}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        JITA_TAMA,
        f"DOCK: {TAMA}",
        "UNLOAD: 5,000.00 m3",
        "--- TRIP 3 ---",
        "UNDOCK",
        TAMA_JITA,
        f"DOCK: {JITA}",
        "LOAD: 5,000.00 m3",
        "UNDOCK",
        JITA_TAMA,
        f"DOCK: {TAMA}",
        "UNLOAD: 5,000.00 m3",
        "DONE: 00:11",
        "MOVED: 15,000.00 m3",
    ]


def test_freighter_may_enter_lowsec_destination_when_only_option(tmp_path):
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, "start_cargo: 100\nwaypoints: []\n")
    lines = haul(JITA, TAMA, "./sde/", cfg, "Obelisk", man)
    assert lines[:6] == [
        f"START: {JITA}",
        "LOAD: 100.00 m3",
        "UNDOCK",
        JITA_TAMA,
        f"DOCK: {TAMA}",
        "UNLOAD: 100.00 m3",
    ]
    assert lines[-1] == "MOVED: 100.00 m3"


# --------------------------------------------------------------------------
# Synthetic SDEs
# --------------------------------------------------------------------------

def _line_sde(b):
    b.system("Home", 0.9).system("Mid", 0.7).system("Away", 0.8)
    b.connect("Home", "Mid", (1, 0, 0), (0, 0, 0))
    b.connect("Mid", "Away", (1, 0, 0), (0, 0, 0))
    b.station("Home", "Home I - Depot", (0, 0, 0))
    b.station("Mid", "Mid I - Hub", (2, 0, 0))
    b.station("Away", "Away I - Market", (1, 0, 0))
    return b.write()


def _pair_sde(b):
    b.system("Home", 0.9).system("Away", 0.8)
    b.connect("Home", "Away", (1, 0, 0), (0, 0, 0))
    b.station("Home", "Home I - Depot", (0, 0, 0))
    b.station("Away", "Away I - Market", (1, 0, 0))
    return b.write()


def test_move_cargo_time_charged_per_operation_and_thousands_format(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, move=600)
    man = write_manifest(tmp_path, "start_cargo: 1234.5\nwaypoints: []\n")
    # 600 load + 600 unload + ~43s of travel -> ~20.7 min -> 00:21
    assert haul("Home I - Depot", "Away I - Market", sde, cfg, "Big Hauler", man) == [
        "START: Home I - Depot",
        "LOAD: 1,234.50 m3",
        "UNDOCK",
        "GO: Home (0.9) -> Away (0.8)",
        "DOCK: Away I - Market",
        "UNLOAD: 1,234.50 m3",
        "DONE: 00:21",
        "MOVED: 1,234.50 m3",
    ]


def test_null_start_cargo_with_waypoint_pickup(sde_builder, tmp_path):
    sde = _line_sde(sde_builder)
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, (
        "start_cargo: null\n"
        "waypoints:\n"
        "  - name: Mid I - Hub\n"
        "    cargo: 300\n"
    ))
    lines = haul("Home I - Depot", "Away I - Market", sde, cfg, "Big Hauler", man)
    assert lines[:-2] == [
        "START: Home I - Depot",
        "UNDOCK",
        "GO: Home (0.9) -> Mid (0.7)",
        "DOCK: Mid I - Hub",
        "LOAD: 300.00 m3",
        "UNDOCK",
        "GO: Mid (0.7) -> Away (0.8)",
        "DOCK: Away I - Market",
        "UNLOAD: 300.00 m3",
    ]
    assert re.fullmatch(r"DONE: \d\d:\d\d", lines[-2])
    assert lines[-1] == "MOVED: 300.00 m3"


def test_start_and_waypoint_cargo_combined_in_one_trip(sde_builder, tmp_path):
    sde = _line_sde(sde_builder)
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, (
        "start_cargo: 700\n"
        "waypoints:\n"
        "  - name: Mid I - Hub\n"
        "    cargo: 800.25\n"
    ))
    lines = haul("Home I - Depot", "Away I - Market", sde, cfg, "Big Hauler", man)
    assert lines[:-2] == [
        "START: Home I - Depot",
        "LOAD: 700.00 m3",
        "UNDOCK",
        "GO: Home (0.9) -> Mid (0.7)",
        "DOCK: Mid I - Hub",
        "LOAD: 800.25 m3",
        "UNDOCK",
        "GO: Mid (0.7) -> Away (0.8)",
        "DOCK: Away I - Market",
        "UNLOAD: 1,500.25 m3",
    ]
    assert lines[-1] == "MOVED: 1,500.25 m3"


def test_no_manifest_means_no_cargo(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path, move=600)
    lines = haul("Home I - Depot", "Away I - Market", sde, cfg, "Big Hauler")
    assert lines[0] == "START: Home I - Depot"
    assert "UNDOCK" in lines
    assert "GO: Home (0.9) -> Away (0.8)" in lines
    assert "DOCK: Away I - Market" in lines
    assert not any(l.startswith(("LOAD", "MOVED", "--- TRIP")) for l in lines)
    # No cargo operations, so the 600s move_cargo time is never spent.
    assert lines[-1] == "DONE: 00:01"


def test_zero_cargo_manifest_has_no_moved_line(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, "start_cargo: 0\nwaypoints: []\n")
    lines = haul("Home I - Depot", "Away I - Market", sde, cfg, "Big Hauler", man)
    assert lines[0] == "START: Home I - Depot"
    assert "GO: Home (0.9) -> Away (0.8)" in lines
    assert not any(l.startswith(("LOAD", "MOVED")) for l in lines)
    assert re.fullmatch(r"DONE: \d\d:\d\d", lines[-1])


def test_start_cargo_split_over_multiple_trips(sde_builder, tmp_path):
    sde = _pair_sde(sde_builder)
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, "start_cargo: 12000\nwaypoints: []\n")
    lines = haul("Home I - Depot", "Away I - Market", sde, cfg, "Small Hauler", man)
    assert lines[0] == "START: Home I - Depot"
    trips = [l for l in lines if l.startswith("---")]
    assert trips == ["--- TRIP 2 ---", "--- TRIP 3 ---"]
    loads = [amount(l, "LOAD") for l in lines if l.startswith("LOAD")]
    unloads = [amount(l, "UNLOAD") for l in lines if l.startswith("UNLOAD")]
    assert len(loads) == 3 and len(unloads) == 3
    assert all(0 < x <= 5000 for x in loads)
    assert sum(loads) == pytest.approx(12000)
    assert sum(unloads) == pytest.approx(12000)
    # Each trip after the first starts by undocking at the end and flying back.
    for i, l in enumerate(lines):
        if l.startswith("--- TRIP"):
            assert lines[i + 1] == "UNDOCK"
            assert lines[i + 2] == "GO: Away (0.8) -> Home (0.9)"
            assert lines[i + 3] == "DOCK: Home I - Depot"
    assert lines[-1] == "MOVED: 12,000.00 m3"


def test_waypoint_with_null_cargo_moves_nothing_extra(sde_builder, tmp_path):
    sde = _line_sde(sde_builder)
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, (
        "start_cargo: 400\n"
        "waypoints:\n"
        "  - name: Mid I - Hub\n"
        "    cargo: null\n"
    ))
    lines = haul("Home I - Depot", "Away I - Market", sde, cfg, "Big Hauler", man)
    assert lines[0] == "START: Home I - Depot"
    assert lines[1] == "LOAD: 400.00 m3"
    assert [l for l in lines if l.startswith("LOAD")] == ["LOAD: 400.00 m3"]
    assert "UNLOAD: 400.00 m3" in lines
    assert lines[-1] == "MOVED: 400.00 m3"


# --------------------------------------------------------------------------
# Freighter security restrictions
# --------------------------------------------------------------------------

def _security_sde(b, with_highsec_route=True):
    b.system("Alpha", 0.9).system("Delta", 0.9).system("Lowsec", 0.3)
    b.connect("Alpha", "Lowsec", (1, 0, 0), (0, 0, 0))
    b.connect("Lowsec", "Delta", (1, 0, 0), (0, 0, 0))
    if with_highsec_route:
        b.system("High1", 0.8).system("High2", 0.7)
        b.connect("Alpha", "High1", (500, 0, 0), (0, 0, 0))
        b.connect("High1", "High2", (500, 0, 0), (0, 0, 0))
        b.connect("High2", "Delta", (500, 0, 0), (0, 0, 0))
    b.station("Alpha", "Alpha I - Station", (0, 0, 0))
    b.station("Delta", "Delta I - Station", (1, 0, 0))
    return b.write()


def _go_lines(lines):
    return [l for l in lines if l.startswith("GO: ")]


def test_non_freighter_takes_fast_lowsec_route(sde_builder, tmp_path):
    sde = _security_sde(sde_builder)
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, "start_cargo: 100\nwaypoints: []\n")
    lines = haul("Alpha I - Station", "Delta I - Station", sde, cfg, "Big Hauler", man)
    assert _go_lines(lines) == ["GO: Alpha (0.9) -> Lowsec (0.3) -> Delta (0.9)"]


def test_freighter_avoids_lowsec_when_highsec_route_exists(sde_builder, tmp_path):
    sde = _security_sde(sde_builder)
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, "start_cargo: 100\nwaypoints: []\n")
    lines = haul("Alpha I - Station", "Delta I - Station", sde, cfg, "Obelisk", man)
    assert _go_lines(lines) == [
        "GO: Alpha (0.9) -> High1 (0.8) -> High2 (0.7) -> Delta (0.9)"
    ]
    assert lines[-1] == "MOVED: 100.00 m3"


def test_freighter_avoids_lowsec_without_manifest(sde_builder, tmp_path):
    sde = _security_sde(sde_builder)
    cfg = write_config(tmp_path)
    lines = haul("Alpha I - Station", "Delta I - Station", sde, cfg, "Obelisk")
    assert _go_lines(lines) == [
        "GO: Alpha (0.9) -> High1 (0.8) -> High2 (0.7) -> Delta (0.9)"
    ]


def test_freighter_uses_lowsec_when_it_is_the_only_route(sde_builder, tmp_path):
    sde = _security_sde(sde_builder, with_highsec_route=False)
    cfg = write_config(tmp_path)
    man = write_manifest(tmp_path, "start_cargo: 100\nwaypoints: []\n")
    lines = haul("Alpha I - Station", "Delta I - Station", sde, cfg, "Obelisk", man)
    assert _go_lines(lines) == ["GO: Alpha (0.9) -> Lowsec (0.3) -> Delta (0.9)"]
    assert "UNLOAD: 100.00 m3" in lines
    assert lines[-1] == "MOVED: 100.00 m3"
