"""Acceptance tests for did_he_say_jump.py (checkpoint 1).

All tests drive the program only through its CLI:
    python did_he_say_jump.py --start ... --end ... --sde ...
"""
import bz2
import csv
import functools
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"
TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
RENS = "Rens VI - Moon 8 - Brutor Tribe Treasury"  # high sec (0.9)
STEGETTE = "Stegette IV - Moon 10 - Modern Finances Depository"  # 0.453 -> 0.5
EGGHELENDE = "Egghelende VII - Moon 22 - Roden Shipyards Factory"  # 0.449 -> 0.4
KRIRALD = "Krirald IX - Moon 1 - Perun Clade Semiosis Theater"  # pochven
ZARZAKH = "Zarzakh - Deathless Custodians - The Fulcrum"


def run(*args):
    cmd = [sys.executable, str(PROGRAM), *args]
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def plan(start, end, *extra):
    return run("--start", start, "--end", end, "--sde", str(SDE), *extra)


def lines_of(result):
    assert result.returncode == 0, (
        f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return [ln.strip() for ln in result.stdout.strip().splitlines() if ln.strip()]


@functools.lru_cache(maxsize=None)
def stations_by_system_name():
    systems = {}
    with bz2.open(SDE / "mapSolarSystems.csv.bz2", "rt", newline="") as fh:
        for row in csv.DictReader(fh):
            systems[row["solarSystemID"]] = row["solarSystemName"]
    out = {}
    with bz2.open(SDE / "staStations.csv.bz2", "rt", newline="") as fh:
        for row in csv.DictReader(fh):
            out.setdefault(systems[row["solarSystemID"]], set()).add(row["stationName"])
    return out


def assert_dock_in_system(line, system):
    assert line.startswith("DOCK: "), line
    station = line[len("DOCK: "):]
    assert station in stations_by_system_name()[system], (
        f"{station!r} is not a station in {system}"
    )


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

def test_example_single_jump():
    out = lines_of(plan(TURNUR, ISBRABATA))
    assert out == [
        f"START: {TURNUR}",
        "UNDOCK",
        "JUMP 0.95 LY: Isbrabata (10K isotopes)",
        f"DOCK: {ISBRABATA}",
        "SUMMARY:",
        "End Cooldown: 00:02",
        "End Fatigue: 00:11",
        "Isotopes Used: 10K",
        "Time Waiting: 00:00",
        "Total LY: 0.95",
    ]


def test_example_single_jump_exact_indentation():
    res = plan(TURNUR, ISBRABATA)
    assert res.returncode == 0, res.stderr
    raw = [ln.rstrip() for ln in res.stdout.strip().splitlines()]
    assert raw == [
        f"START: {TURNUR}",
        "UNDOCK",
        "JUMP 0.95 LY: Isbrabata (10K isotopes)",
        f"DOCK: {ISBRABATA}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:11",
        "  Isotopes Used: 10K",
        "  Time Waiting: 00:00",
        "  Total LY: 0.95",
    ]


def test_example_two_jumps_with_midpoint():
    res = plan(TURNUR, AHBAZON)
    assert res.returncode == 0, res.stderr
    raw = [ln.rstrip() for ln in res.stdout.strip().splitlines()]
    assert len(raw) == 13, res.stdout
    assert raw[0] == f"START: {TURNUR}"
    assert raw[1] == "UNDOCK"
    assert raw[2] == "JUMP 3.07 LY: Egghelende (31K isotopes)"
    # The station name in the spec example is not present in the bundled SDE,
    # so only require that the dock is a real station in Egghelende.
    assert_dock_in_system(raw[3], "Egghelende")
    assert raw[4:] == [
        "UNDOCK",
        "JUMP 7.16 LY: Ahbazon (72K isotopes)",
        f"DOCK: {AHBAZON}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:21",
        "  Isotopes Used: 103K",
        "  Time Waiting: 00:02",
        "  Total LY: 10.22",
    ]


# ---------------------------------------------------------------------------
# Single-jump variations (no ambiguity in fatigue/cooldown model)
# ---------------------------------------------------------------------------

def test_single_jump_to_low_sec_just_below_rounding_threshold():
    # Egghelende security 0.449 rounds to 0.4 -> valid destination.
    out = lines_of(plan(TURNUR, EGGHELENDE))
    assert out == [
        f"START: {TURNUR}",
        "UNDOCK",
        "JUMP 3.07 LY: Egghelende (31K isotopes)",
        f"DOCK: {EGGHELENDE}",
        "SUMMARY:",
        "End Cooldown: 00:02",
        "End Fatigue: 00:14",
        "Isotopes Used: 31K",
        "Time Waiting: 00:00",
        "Total LY: 3.07",
    ]


def test_start_in_high_sec_is_allowed():
    out = lines_of(plan(RENS, ISBRABATA))
    assert out == [
        f"START: {RENS}",
        "UNDOCK",
        "JUMP 5.14 LY: Isbrabata (52K isotopes)",
        f"DOCK: {ISBRABATA}",
        "SUMMARY:",
        "End Cooldown: 00:02",
        "End Fatigue: 00:16",
        "Isotopes Used: 52K",
        "Time Waiting: 00:00",
        "Total LY: 5.14",
    ]


def test_reduction_zero_hours_formatting():
    # Effective distance == real distance: fatigue 10*(1+5.14)=61.4 -> 01:02
    out = lines_of(plan(RENS, ISBRABATA, "--reduction", "0"))
    assert out[-5:] == [
        "End Cooldown: 00:07",
        "End Fatigue: 01:02",
        "Isotopes Used: 52K",
        "Time Waiting: 00:00",
        "Total LY: 5.14",
    ]


def test_reduction_fifty():
    out = lines_of(plan(TURNUR, ISBRABATA, "--reduction", "50"))
    assert out[-5:] == [
        "End Cooldown: 00:02",
        "End Fatigue: 00:15",
        "Isotopes Used: 10K",
        "Time Waiting: 00:00",
        "Total LY: 0.95",
    ]


@pytest.mark.parametrize(
    "fuel, expected",
    [("1", "1K"), ("500", "1K"), ("3000", "3K"), ("5000", "5K"), ("10000", "10K")],
)
def test_fuel_scales_isotopes_and_rounds_up_to_thousands(fuel, expected):
    out = lines_of(plan(TURNUR, ISBRABATA, "--fuel", fuel))
    assert out[2] == f"JUMP 0.95 LY: Isbrabata ({expected} isotopes)"
    assert f"Isotopes Used: {expected}" in out


def test_fuel_on_longer_jump():
    # 5.1426 LY * 1000 isotopes = 5142.6 -> 6K
    out = lines_of(plan(RENS, ISBRABATA, "--fuel", "1000"))
    assert out[2] == "JUMP 5.14 LY: Isbrabata (6K isotopes)"
    assert "Isotopes Used: 6K" in out


def test_explicit_defaults_match_implicit_defaults():
    a = plan(TURNUR, AHBAZON)
    b = plan(TURNUR, AHBAZON, "--range", "10", "--fuel", "10000", "--reduction", "90")
    assert a.returncode == 0 and b.returncode == 0
    assert a.stdout == b.stdout


# ---------------------------------------------------------------------------
# Multi-jump routing
# ---------------------------------------------------------------------------

def test_range_limit_forces_more_jumps():
    out = lines_of(plan(TURNUR, AHBAZON, "--range", "5"))
    assert out[0] == f"START: {TURNUR}"
    assert out[1] == "UNDOCK"
    assert out[2] == "JUMP 3.91 LY: Basgerin (40K isotopes)"
    assert_dock_in_system(out[3], "Basgerin")
    assert out[4] == "UNDOCK"
    assert out[5] == "JUMP 4.59 LY: Adeel (46K isotopes)"
    assert_dock_in_system(out[6], "Adeel")
    assert out[7] == "UNDOCK"
    assert out[8] == "JUMP 4.44 LY: Ahbazon (45K isotopes)"
    assert out[9] == f"DOCK: {AHBAZON}"
    assert out[10] == "SUMMARY:"
    assert out[-1] == "Total LY: 12.94"
    assert len(out) == 16


def test_min_total_ly_beats_waiting_with_no_reduction():
    # QA round 1 / team decision: among fewest-jump routes the lowest total
    # LY wins even if it needs more waiting.  With 0% reduction the
    # Egghelende midpoint (10.22 LY, 5 min waiting) therefore beats the
    # Isbrabata midpoint (10.25 LY, 2 min waiting).  This replaces the
    # earlier test that expected the minimum-waiting route.
    out = lines_of(plan(TURNUR, AHBAZON, "--reduction", "0"))
    assert out[2] == "JUMP 3.07 LY: Egghelende (31K isotopes)"
    assert_dock_in_system(out[3], "Egghelende")
    assert out[4] == "UNDOCK"
    assert out[5] == "JUMP 7.16 LY: Ahbazon (72K isotopes)"
    assert out[6] == f"DOCK: {AHBAZON}"
    assert out[7:] == [
        "SUMMARY:",
        "End Cooldown: 00:04",
        "End Fatigue: 04:59",
        "Isotopes Used: 103K",
        "Time Waiting: 00:05",
        "Total LY: 10.22",
    ]


def test_output_is_deterministic():
    a = plan(TURNUR, AHBAZON, "--range", "5")
    b = plan(TURNUR, AHBAZON, "--range", "5")
    assert a.returncode == 0
    assert a.stdout == b.stdout


# ---------------------------------------------------------------------------
# Invalid inputs
# ---------------------------------------------------------------------------

def assert_rejected(res):
    assert res.returncode != 0, res.stdout
    assert "SUMMARY" not in res.stdout


@pytest.mark.parametrize(
    "end",
    # Checkpoint 3: high-sec ends (RENS, STEGETTE) are now valid destinations.
    [KRIRALD, ZARZAKH],
    ids=["pochven", "zarzakh"],
)
def test_invalid_end_station_rejected(end):
    assert_rejected(plan(TURNUR, end))


@pytest.mark.parametrize(
    "start, end",
    [
        ("Not A Real Station", ISBRABATA),
        (TURNUR, "Not A Real Station"),
        ("Turnur", ISBRABATA),  # system name, not a station
        (TURNUR, "Isbrabata"),
    ],
    ids=["bad-start", "bad-end", "start-system", "end-system"],
)
def test_unknown_station_rejected(start, end):
    assert_rejected(plan(start, end))


@pytest.mark.parametrize(
    "extra",
    [
        ["--range", "4"],
        ["--range", "11"],
        ["--fuel", "0"],
        ["--fuel", "10001"],
        ["--reduction", "-1"],
        ["--reduction", "101"],
    ],
    ids=["range-low", "range-high", "fuel-low", "fuel-high", "red-low", "red-high"],
)
def test_out_of_range_options_rejected(extra):
    assert_rejected(plan(TURNUR, ISBRABATA, *extra))


@pytest.mark.parametrize("extra", [["--range", "5"], ["--fuel", "1"], ["--reduction", "100"]])
def test_boundary_options_accepted(extra):
    res = plan(TURNUR, ISBRABATA, *extra)
    out = lines_of(res)
    assert out[2].startswith("JUMP 0.95 LY: Isbrabata (")


def test_reduction_hundred_gives_minimum_fatigue():
    out = lines_of(plan(TURNUR, ISBRABATA, "--reduction", "100"))
    assert "End Fatigue: 00:10" in out
    assert "End Cooldown: 00:01" in out
