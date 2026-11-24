"""Acceptance tests for did_he_say_jump.py (checkpoint 1).

Tests exercise only the public CLI: `python did_he_say_jump.py ...`.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"


def _sde_dir() -> Path:
    for cand in (ROOT / "sde", Path(__file__).resolve().parent / "sde"):
        if (cand / "mapSolarSystems.csv.bz2").exists():
            return cand
    return ROOT / "sde"


SDE = _sde_dir()
TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
AMARR = "Amarr VIII (Oris) - Emperor Family Academy"


def run(*args, sde=True):
    cmd = [sys.executable, str(PROGRAM), *args]
    if sde:
        cmd += ["--sde", str(SDE)]
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def lines_of(out: str):
    return [l.rstrip() for l in out.strip("\n").splitlines()]


def ok(*args):
    r = run(*args)
    assert r.returncode == 0, f"exit={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}"
    return lines_of(r.stdout)


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

def test_example_single_jump_default_options():
    out = ok("--start", TURNUR, "--end", ISBRABATA)
    assert out == [
        "START: Turnur III - Moon 18 - Freedom Extension Storage",
        "UNDOCK",
        "JUMP 0.95 LY: Isbrabata (10K isotopes)",
        "DOCK: Isbrabata VII - Boundless Creation Factory",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:11",
        "  Isotopes Used: 10K",
        "  Time Waiting: 00:00",
        "  Total LY: 0.95",
    ]


def test_example_two_jumps_with_midpoint():
    out = ok("--start", TURNUR, "--end", AHBAZON)
    assert len(out) == 13, out
    assert out[0] == "START: Turnur III - Moon 18 - Freedom Extension Storage"
    assert out[1] == "UNDOCK"
    assert out[2] == "JUMP 3.07 LY: Egghelende (31K isotopes)"
    # The midpoint must dock at a station located in Egghelende.
    assert out[3].startswith("DOCK: Egghelende "), out[3]
    assert out[4] == "UNDOCK"
    assert out[5:] == [
        "JUMP 7.16 LY: Ahbazon (72K isotopes)",
        "DOCK: Ahbazon VI - Imperial Shipment Storage",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:21",
        "  Isotopes Used: 103K",
        "  Time Waiting: 00:02",
        "  Total LY: 10.22",
    ]


def test_explicit_default_options_match_defaults():
    a = ok("--start", TURNUR, "--end", AHBAZON)
    b = ok("--start", TURNUR, "--end", AHBAZON,
           "--range", "10", "--fuel", "10000", "--reduction", "90")
    assert a == b


def test_output_is_deterministic():
    a = ok("--start", TURNUR, "--end", AHBAZON)
    b = ok("--start", TURNUR, "--end", AHBAZON)
    assert a == b


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------

def test_fuel_option_scales_isotopes_and_ceils_to_thousands():
    out = ok("--start", TURNUR, "--end", ISBRABATA, "--fuel", "2500")
    assert "JUMP 0.95 LY: Isbrabata (3K isotopes)" in out
    assert "  Isotopes Used: 3K" in out


def test_fuel_minimum_ceils_up_to_one_thousand():
    out = ok("--start", TURNUR, "--end", ISBRABATA, "--fuel", "1")
    assert "JUMP 0.95 LY: Isbrabata (1K isotopes)" in out
    assert "  Isotopes Used: 1K" in out


def test_reduction_zero_uses_full_distance_for_fatigue():
    out = ok("--start", TURNUR, "--end", ISBRABATA, "--reduction", "0")
    assert out == [
        "START: Turnur III - Moon 18 - Freedom Extension Storage",
        "UNDOCK",
        "JUMP 0.95 LY: Isbrabata (10K isotopes)",
        "DOCK: Isbrabata VII - Boundless Creation Factory",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:20",
        "  Isotopes Used: 10K",
        "  Time Waiting: 00:00",
        "  Total LY: 0.95",
    ]


def test_reduction_fifty_percent():
    out = ok("--start", TURNUR, "--end", ISBRABATA, "--reduction", "50")
    assert "  End Fatigue: 00:15" in out
    assert "  End Cooldown: 00:02" in out
    assert "  Time Waiting: 00:00" in out


def test_range_five_forces_more_jumps():
    out = ok("--start", TURNUR, "--end", AHBAZON, "--range", "5")
    jumps = [l for l in out if l.startswith("JUMP ")]
    assert jumps == [
        "JUMP 3.91 LY: Basgerin (40K isotopes)",
        "JUMP 4.59 LY: Adeel (46K isotopes)",
        "JUMP 4.44 LY: Ahbazon (45K isotopes)",
    ]
    docks = [l for l in out if l.startswith("DOCK: ")]
    assert len(docks) == 3
    assert docks[0].startswith("DOCK: Basgerin ")
    assert docks[1].startswith("DOCK: Adeel ")
    assert docks[2] == "DOCK: Ahbazon VI - Imperial Shipment Storage"
    assert out.count("UNDOCK") == 3
    # QA round 1: total is ceil(total LY * fuel) once (129.4K -> 130K), not
    # the sum of per-jump rounded values (40K + 46K + 45K = 131K).
    assert "  Isotopes Used: 130K" in out
    assert "  Total LY: 12.94" in out
    # every jump must be within range
    for j in jumps:
        ly = float(re.match(r"JUMP (\d+\.\d\d) LY", j).group(1))
        assert ly <= 5.0


def test_structure_alternates_undock_jump_dock():
    out = ok("--start", TURNUR, "--end", AHBAZON, "--range", "5")
    assert out[0] == f"START: {TURNUR}"
    i = 1
    while out[i] != "SUMMARY:":
        assert out[i] == "UNDOCK"
        assert re.fullmatch(r"JUMP \d+\.\d\d LY: .+ \(\d[\d,]*K isotopes\)", out[i + 1]), out[i + 1]
        assert out[i + 2].startswith("DOCK: ")
        i += 3
    summary = out[i:]
    assert len(summary) == 6
    assert re.fullmatch(r"  End Cooldown: \d\d+:\d\d", summary[1])
    assert re.fullmatch(r"  End Fatigue: \d\d+:\d\d", summary[2])
    assert re.fullmatch(r"  Isotopes Used: \d{1,3}(,\d{3})*K", summary[3])
    assert re.fullmatch(r"  Time Waiting: \d\d+:\d\d", summary[4])
    assert re.fullmatch(r"  Total LY: \d+\.\d\d", summary[5])


def test_start_in_high_sec_is_allowed():
    out = ok("--start", AMARR, "--end", AHBAZON)
    assert out == [
        "START: Amarr VIII (Oris) - Emperor Family Academy",
        "UNDOCK",
        "JUMP 5.57 LY: Ahbazon (56K isotopes)",
        "DOCK: Ahbazon VI - Imperial Shipment Storage",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:16",
        "  Isotopes Used: 56K",
        "  Time Waiting: 00:00",
        "  Total LY: 5.57",
    ]


# ---------------------------------------------------------------------------
# Invalid input
# ---------------------------------------------------------------------------

def _fails(*args, sde=True):
    r = run(*args, sde=sde)
    assert r.returncode != 0, f"expected failure\nstdout={r.stdout}\nstderr={r.stderr}"
    assert "SUMMARY:" not in r.stdout


# Checkpoint 3 changed this: high-sec destinations (including Ney, 0.457 ->
# rounds to 0.5) are now planned via a low-sec entry system and stargates.
# See test_high_sec.py.
def test_end_in_high_sec_now_accepted():
    r = run("--start", TURNUR, "--end", AMARR)
    assert r.returncode == 0, r.stderr
    assert lines_of(r.stdout)[-7] == f"DOCK: {AMARR}"


def test_end_in_pochven_rejected():
    _fails("--start", TURNUR, "--end", "Kino VII - Moon 13 - Perun Clade Porevitium Vault")


def test_end_in_zarzakh_rejected():
    _fails("--start", TURNUR, "--end", "Zarzakh - Deathless Custodians - The Fulcrum")


def test_unknown_end_station_rejected():
    _fails("--start", TURNUR, "--end", "Not A Real Station")


def test_unknown_start_station_rejected():
    _fails("--start", "Not A Real Station", "--end", AHBAZON)


def test_system_name_is_not_a_station():
    _fails("--start", TURNUR, "--end", "Ahbazon")


@pytest.mark.parametrize("value", ["4", "11", "abc"])
def test_range_out_of_bounds_rejected(value):
    _fails("--start", TURNUR, "--end", ISBRABATA, "--range", value)


@pytest.mark.parametrize("value", ["0", "10001"])
def test_fuel_out_of_bounds_rejected(value):
    _fails("--start", TURNUR, "--end", ISBRABATA, "--fuel", value)


@pytest.mark.parametrize("value", ["-1", "101"])
def test_reduction_out_of_bounds_rejected(value):
    _fails("--start", TURNUR, "--end", ISBRABATA, "--reduction", value)


def test_missing_required_arguments_rejected():
    _fails("--end", ISBRABATA)
    _fails("--start", TURNUR)
