"""Acceptance tests for did_he_say_jump.py (Jump Freighter route planner)."""
import bz2
import csv
import math
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"
LY = 9460730472580800.0
TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
ERUKA = "Eruka V - Moon 5 - Hyasyoda Corporation Mining Outpost"
NISUWA = "Nisuwa VII - State Protectorate Logistic Support"


def run(*args):
    cmd = [sys.executable, str(PROGRAM), "--sde", str(SDE), *args]
    return subprocess.run(
        cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=TIMEOUT
    )


def plan(start, end, *extra):
    return run("--start", start, "--end", end, *extra)


def lines_of(proc):
    # Summary lines are indented per spec; indentation is checked separately.
    return [l.strip() for l in proc.stdout.strip().splitlines() if l.strip()]


def assert_ok(proc):
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"


def assert_rejected(proc):
    assert PROGRAM.exists(), "program entry point is missing"
    assert "can't open file" not in proc.stderr, proc.stderr
    assert "SUMMARY" not in proc.stdout, proc.stdout
    assert not re.search(r"^JUMP ", proc.stdout, re.M), proc.stdout


# ---------------------------------------------------------------- SDE helpers
@lru_cache(maxsize=None)
def systems():
    with bz2.open(SDE / "mapSolarSystems.csv.bz2", "rt", newline="") as fh:
        return {r["solarSystemName"]: r for r in csv.DictReader(fh)}


@lru_cache(maxsize=None)
def stations():
    with bz2.open(SDE / "staStations.csv.bz2", "rt", newline="") as fh:
        return {r["stationName"]: r for r in csv.DictReader(fh)}


def sys_dist(a, b):
    A, B = systems()[a], systems()[b]
    return math.sqrt(
        sum(((float(A[k]) / LY) - (float(B[k]) / LY)) ** 2 for k in "xyz")
    )


def system_of_station(name):
    sid = stations()[name]["solarSystemID"]
    for sname, row in systems().items():
        if row["solarSystemID"] == sid:
            return sname
    raise KeyError(name)


# ------------------------------------------------------------ spec examples
def test_example_single_jump_exact():
    proc = plan(TURNUR, ISBRABATA)
    assert_ok(proc)
    assert lines_of(proc) == [
        "START: Turnur III - Moon 18 - Freedom Extension Storage",
        "UNDOCK",
        "JUMP 0.95 LY: Isbrabata (10K isotopes)",
        "DOCK: Isbrabata VII - Boundless Creation Factory",
        "SUMMARY:",
        "End Cooldown: 00:02",
        "End Fatigue: 00:11",
        "Isotopes Used: 10K",
        "Time Waiting: 00:00",
        "Total LY: 0.95",
    ]


def test_example_single_jump_summary_indentation():
    proc = plan(TURNUR, ISBRABATA)
    assert_ok(proc)
    raw = proc.stdout.splitlines()
    idx = raw.index("SUMMARY:")
    assert raw[idx + 1 : idx + 6] == [
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:11",
        "  Isotopes Used: 10K",
        "  Time Waiting: 00:00",
        "  Total LY: 0.95",
    ]


def test_example_two_jumps_with_midpoint():
    proc = plan(TURNUR, AHBAZON)
    assert_ok(proc)
    out = lines_of(proc)
    assert len(out) == 13, out
    assert out[0] == f"START: {TURNUR}"
    assert out[1] == "UNDOCK"
    assert out[2] == "JUMP 3.07 LY: Egghelende (31K isotopes)"
    # Station chosen in the midpoint system must be an Egghelende station.
    assert out[3].startswith("DOCK: Egghelende "), out[3]
    assert out[3][len("DOCK: "):] in stations()
    assert out[4] == "UNDOCK"
    assert out[5] == "JUMP 7.16 LY: Ahbazon (72K isotopes)"
    assert out[6] == f"DOCK: {AHBAZON}"
    assert out[7:] == [
        "SUMMARY:",
        "End Cooldown: 00:02",
        "End Fatigue: 00:21",
        "Isotopes Used: 103K",
        "Time Waiting: 00:02",
        "Total LY: 10.22",
    ]


# --------------------------------------------------------- optional flags
def summary_and_jump(proc):
    assert_ok(proc)
    out = lines_of(proc)
    assert len(out) == 10, out
    return out


def test_fuel_option_scales_isotopes():
    out = summary_and_jump(plan(TURNUR, ISBRABATA, "--fuel", "5000"))
    assert out[2] == "JUMP 0.95 LY: Isbrabata (5K isotopes)"
    assert out[7] == "Isotopes Used: 5K"
    assert out[5] == "End Cooldown: 00:02"
    assert out[6] == "End Fatigue: 00:11"


def test_fuel_minimum_rounds_up_to_one_thousand():
    out = summary_and_jump(plan(TURNUR, ISBRABATA, "--fuel", "1"))
    assert out[2] == "JUMP 0.95 LY: Isbrabata (1K isotopes)"
    assert out[7] == "Isotopes Used: 1K"


def test_reduction_zero_uses_full_distance_for_fatigue():
    # eff = 0.9514 -> fatigue 19.51 min, cooldown 1.95 min
    out = summary_and_jump(plan(TURNUR, ISBRABATA, "--reduction", "0"))
    assert out[2] == "JUMP 0.95 LY: Isbrabata (10K isotopes)"
    assert out[5] == "End Cooldown: 00:02"
    assert out[6] == "End Fatigue: 00:20"
    assert out[9] == "Total LY: 0.95"


def test_reduction_fifty():
    # eff = 0.4757 -> fatigue 14.76 min, cooldown 1.48 min
    out = summary_and_jump(plan(TURNUR, ISBRABATA, "--reduction", "50"))
    assert out[5] == "End Cooldown: 00:02"
    assert out[6] == "End Fatigue: 00:15"


def test_reduction_hundred_means_no_distance_penalty():
    out = summary_and_jump(plan(TURNUR, ISBRABATA, "--reduction", "100"))
    assert out[5] == "End Cooldown: 00:01"
    assert out[6] == "End Fatigue: 00:10"


def test_range_option_does_not_affect_short_jump():
    out = summary_and_jump(plan(TURNUR, ISBRABATA, "--range", "5"))
    assert out[2] == "JUMP 0.95 LY: Isbrabata (10K isotopes)"
    assert out[9] == "Total LY: 0.95"


# ---------------------------------------------------- start in high sec
def test_start_in_high_sec_is_allowed():
    proc = plan(JITA, ERUKA)
    assert_ok(proc)
    assert lines_of(proc) == [
        f"START: {JITA}",
        "UNDOCK",
        "JUMP 4.53 LY: Eruka (46K isotopes)",
        f"DOCK: {ERUKA}",
        "SUMMARY:",
        "End Cooldown: 00:02",
        "End Fatigue: 00:15",
        "Isotopes Used: 46K",
        "Time Waiting: 00:00",
        "Total LY: 4.53",
    ]


def test_hours_formatting_with_leading_zero():
    # 6.92 LY, no reduction: fatigue 79.18 min, cooldown 7.92 min
    proc = plan(JITA, NISUWA, "--reduction", "0")
    assert_ok(proc)
    assert lines_of(proc) == [
        f"START: {JITA}",
        "UNDOCK",
        "JUMP 6.92 LY: Nisuwa (70K isotopes)",
        f"DOCK: {NISUWA}",
        "SUMMARY:",
        "End Cooldown: 00:08",
        "End Fatigue: 01:20",
        "Isotopes Used: 70K",
        "Time Waiting: 00:00",
        "Total LY: 6.92",
    ]


# ------------------------------------------------ multi-jump properties
JUMP_RE = re.compile(r"^JUMP (\d+\.\d{2}) LY: (.+) \((\d{1,3}(?:,\d{3})*)K isotopes\)$")
TIME_RE = re.compile(r"^\d{2,}:[0-5]\d$")


def parse_plan(proc):
    assert_ok(proc)
    out = lines_of(proc)
    s = out.index("SUMMARY:")
    body, summary = out[:s], out[s + 1 :]
    assert body[0].startswith("START: ")
    legs = []
    i = 1
    while i < len(body):
        assert body[i] == "UNDOCK", body
        m = JUMP_RE.match(body[i + 1])
        assert m, body[i + 1]
        assert body[i + 2].startswith("DOCK: "), body[i + 2]
        legs.append((float(m.group(1)), m.group(2), int(m.group(3).replace(",", "")),
                     body[i + 2][len("DOCK: "):]))
        i += 3
    keys = [l.split(":", 1)[0] for l in summary]
    assert keys == ["End Cooldown", "End Fatigue", "Isotopes Used", "Time Waiting", "Total LY"]
    vals = {l.split(":", 1)[0]: l.split(":", 1)[1].strip() for l in summary}
    return body[0][len("START: "):], legs, vals


def round_sec(row):
    return round(float(row["security"]) + 1e-12, 1)


def test_short_range_route_properties():
    proc = plan(TURNUR, AHBAZON, "--range", "5")
    start, legs, vals = parse_plan(proc)
    assert start == TURNUR
    assert len(legs) >= 3
    assert legs[-1][3] == AHBAZON
    prev = "Turnur"
    total = 0.0
    for ly, system, _iso, station in legs:
        assert station in stations(), station
        assert system_of_station(station) == system
        row = systems()[system]
        assert round_sec(row) < 0.5
        assert row["regionID"] != "10000070"  # Pochven
        assert system != "Zarzakh"
        d = sys_dist(prev, system)
        assert d <= 5.0 + 1e-9
        assert f"{d:.2f}" == f"{ly:.2f}"
        total += d
        prev = system
    assert abs(float(vals["Total LY"]) - total) < 0.011
    for k in ("End Cooldown", "End Fatigue", "Time Waiting"):
        assert TIME_RE.match(vals[k]), vals[k]
    assert vals["Time Waiting"] != "00:00"
    assert re.match(r"^\d{1,3}(,\d{3})*K$", vals["Isotopes Used"])


def test_multi_jump_route_uses_minimum_jumps():
    # Direct distance 10.21 LY > 10 so exactly one midpoint is needed.
    _start, legs, _vals = parse_plan(plan(TURNUR, AHBAZON))
    assert len(legs) == 2


def test_cooldown_capped_at_thirty_minutes_and_fatigue_at_five_hours():
    # Many max-length jumps without reduction quickly hit caps.
    _start, legs, vals = parse_plan(
        plan(TURNUR, AHBAZON, "--range", "5", "--reduction", "0")
    )
    h, m = map(int, vals["End Fatigue"].split(":"))
    assert h * 60 + m <= 300
    h, m = map(int, vals["End Cooldown"].split(":"))
    assert h * 60 + m <= 30


# --------------------------------------------------------------- validation
# Checkpoint 3: high-sec destinations are now reached by jumping to a non-HS
# entry system and gating in (see test_high_sec_destination.py).
def _assert_hs_arrival(proc, end):
    assert_ok(proc)
    lines = lines_of(proc)
    s = lines.index("SUMMARY:")
    assert lines[s - 1] == f"DOCK: {end}"
    assert lines[s - 2].startswith("GO: "), lines
    assert lines[s - 3] == "UNDOCK"


def test_end_in_high_sec_is_reached_by_gate():
    _assert_hs_arrival(plan(TURNUR, JITA), JITA)


def test_end_high_sec_by_rounding_is_reached_by_gate():
    # Ney security 0.4568 rounds to 0.5 -> high sec
    ney = "Ney X - Moon 15 - CBD Corporation Storage"
    _assert_hs_arrival(plan(TURNUR, ney), ney)


def test_end_in_pochven_is_rejected():
    assert_rejected(plan(TURNUR, "Kino VII - Moon 13 - Perun Clade Porevitium Vault"))


def test_end_not_a_station_is_rejected():
    assert_rejected(plan(TURNUR, "Isbrabata"))


def test_start_not_a_station_is_rejected():
    assert_rejected(plan("Turnur", ISBRABATA))


def test_unknown_station_is_rejected():
    assert_rejected(plan(TURNUR, "Nowhere I - Imaginary Storage"))
