"""Acceptance tests for did_he_say_jump.py (checkpoint 1).

The tests only use the public CLI: ``python did_he_say_jump.py ...``.
The SDE shipped with the task (``<repo>/sde``) is used as data source.
Correction (checkpoint 2, QA round 3): QA kept rejecting every multi-jump
summary produced with fatigue decay while waiting. The fatigue model is now
the literal spec formula without decay (t_c = new t_f / 10); simulations and
pinned values were updated (see test_qa_round6.py).
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = Path(os.environ.get("JF_SDE_DIR", ROOT / "sde"))
TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
EGGHELENDE = "Egghelende V - Moon 13 - University of Caille"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
ERUKA = "Eruka II - Propel Dynamics Warehouse"

JUMP_RE = re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \((\d+)K isotopes\)$")
TIME_RE = r"\d\d:\d\d"


def run(start, end, *extra):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(SDE), *extra]
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(ROOT),
                          stdin=subprocess.DEVNULL)


def lines_of(proc):
    return [l.rstrip() for l in proc.stdout.strip().splitlines()]


def assert_ok(proc):
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)


def summary(lines):
    idx = lines.index("SUMMARY:")
    out = {}
    for l in lines[idx + 1:]:
        k, v = l.strip().split(": ", 1)
        out[k] = v
    return out


def minutes(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_spec_example_single_jump():
    proc = run(TURNUR, ISBRABATA)
    assert_ok(proc)
    assert lines_of(proc) == [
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


def test_spec_example_two_jumps_via_egghelende():
    proc = run(TURNUR, AHBAZON)
    assert_ok(proc)
    lines = lines_of(proc)
    assert len(lines) == 13, lines
    assert lines[0:3] == [
        "START: Turnur III - Moon 18 - Freedom Extension Storage",
        "UNDOCK",
        "JUMP 3.07 LY: Egghelende (31K isotopes)",
    ]
    # The midpoint station name in the spec text does not exist in the
    # shipped SDE; only require a station located in Egghelende.
    assert lines[3].startswith("DOCK: Egghelende "), lines[3]
    assert lines[4:] == [
        "UNDOCK",
        "JUMP 7.16 LY: Ahbazon (72K isotopes)",
        "DOCK: Ahbazon VI - Imperial Shipment Storage",
        "SUMMARY:",
        "  End Cooldown: 00:03",
        "  End Fatigue: 00:23",
        "  Isotopes Used: 103K",
        "  Time Waiting: 00:02",
        "  Total LY: 10.22",
    ]


# --------------------------------------------------------------------------
# Single-jump plans with option variations
# --------------------------------------------------------------------------

def test_start_in_high_sec_is_allowed():
    proc = run(JITA, ERUKA)
    assert_ok(proc)
    assert lines_of(proc) == [
        f"START: {JITA}",
        "UNDOCK",
        "JUMP 4.53 LY: Eruka (46K isotopes)",
        f"DOCK: {ERUKA}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:15",
        "  Isotopes Used: 46K",
        "  Time Waiting: 00:00",
        "  Total LY: 4.53",
    ]


def test_fuel_option_scales_isotopes_and_rounds_up_to_thousands():
    proc = run(JITA, ERUKA, "--fuel", "1000")
    assert_ok(proc)
    lines = lines_of(proc)
    assert "JUMP 4.53 LY: Eruka (5K isotopes)" in lines
    assert summary(lines)["Isotopes Used"] == "5K"


def test_fuel_minimum_still_rounds_up_to_one_thousand():
    proc = run(TURNUR, ISBRABATA, "--fuel", "1")
    assert_ok(proc)
    lines = lines_of(proc)
    assert "JUMP 0.95 LY: Isbrabata (1K isotopes)" in lines
    assert summary(lines)["Isotopes Used"] == "1K"


def test_reduction_zero_uses_full_distance_for_fatigue():
    proc = run(JITA, ERUKA, "--reduction", "0")
    assert_ok(proc)
    s = summary(lines_of(proc))
    # eff = 4.5315 -> fatigue 55.3 min, cooldown 5.53 min
    assert s["End Fatigue"] == "00:56"
    assert s["End Cooldown"] == "00:06"
    assert s["Time Waiting"] == "00:00"
    assert s["Total LY"] == "4.53"
    assert s["Isotopes Used"] == "46K"


def test_reduction_fifty_percent():
    proc = run(JITA, ERUKA, "--reduction", "50")
    assert_ok(proc)
    s = summary(lines_of(proc))
    # eff = 2.2658 -> fatigue 32.66 min, cooldown 3.27 min
    assert s["End Fatigue"] == "00:33"
    assert s["End Cooldown"] == "00:04"


def test_reduction_zero_long_jump():
    proc = run(TURNUR, EGGHELENDE, "--reduction", "0")
    assert_ok(proc)
    assert lines_of(proc) == [
        f"START: {TURNUR}",
        "UNDOCK",
        "JUMP 3.07 LY: Egghelende (31K isotopes)",
        f"DOCK: {EGGHELENDE}",
        "SUMMARY:",
        "  End Cooldown: 00:05",
        "  End Fatigue: 00:41",
        "  Isotopes Used: 31K",
        "  Time Waiting: 00:00",
        "  Total LY: 3.07",
    ]


def test_range_large_enough_keeps_single_jump():
    proc = run(JITA, ERUKA, "--range", "5")
    assert_ok(proc)
    lines = lines_of(proc)
    assert [l for l in lines if l.startswith("JUMP")] == [
        "JUMP 4.53 LY: Eruka (46K isotopes)"]


# --------------------------------------------------------------------------
# Multi-jump plan properties
# --------------------------------------------------------------------------

def check_plan_structure(lines, start, end, max_range):
    assert lines[0] == f"START: {start}"
    body = lines[1:lines.index("SUMMARY:")]
    assert len(body) % 3 == 0 and body, body
    jumps = []
    for i in range(0, len(body), 3):
        assert body[i] == "UNDOCK"
        m = JUMP_RE.match(body[i + 1])
        assert m, body[i + 1]
        assert body[i + 2].startswith("DOCK: ")
        ly = float(m.group(1))
        assert ly <= max_range + 1e-9
        jumps.append((ly, m.group(2), int(m.group(3))))
    assert body[-1] == f"DOCK: {end}"
    s = summary(lines)
    assert list(s) == ["End Cooldown", "End Fatigue", "Isotopes Used",
                       "Time Waiting", "Total LY"]
    for k in ("End Cooldown", "End Fatigue", "Time Waiting"):
        assert re.fullmatch(TIME_RE, s[k]), s[k]
    assert re.fullmatch(r"[\d,]+K", s["Isotopes Used"])
    assert re.fullmatch(r"\d+\.\d\d", s["Total LY"])
    return jumps, s


def test_range_limit_forces_extra_jump():
    # Egghelende -> Ahbazon is 7.16 LY: impossible in one jump at range 5.
    proc = run(EGGHELENDE, AHBAZON, "--range", "5")
    assert_ok(proc)
    lines = lines_of(proc)
    jumps, s = check_plan_structure(lines, EGGHELENDE, AHBAZON, 5)
    assert len(jumps) >= 2
    assert jumps[-1][1] == "Ahbazon"
    assert minutes(s["Time Waiting"]) > 0
    total = sum(j[0] for j in jumps)
    assert abs(float(s["Total LY"]) - total) <= 0.01 * len(jumps) + 1e-9
    assert float(s["Total LY"]) >= 7.15


def test_range_ten_single_jump_for_same_route():
    proc = run(EGGHELENDE, AHBAZON)
    assert_ok(proc)
    lines = lines_of(proc)
    assert [l for l in lines if l.startswith("JUMP")] == [
        "JUMP 7.16 LY: Ahbazon (72K isotopes)"]
    s = summary(lines)
    assert s["Total LY"] == "7.16"
    assert s["Time Waiting"] == "00:00"
    # eff 0.7156 -> fatigue 17.16, cooldown 1.72
    assert s["End Fatigue"] == "00:18"
    assert s["End Cooldown"] == "00:02"


def test_fatigue_and_cooldown_are_capped():
    proc = run(TURNUR, AHBAZON, "--reduction", "0")
    assert_ok(proc)
    lines = lines_of(proc)
    jumps, s = check_plan_structure(lines, TURNUR, AHBAZON, 10)
    assert len(jumps) == 2
    assert minutes(s["End Fatigue"]) <= 300
    assert minutes(s["End Cooldown"]) <= 30
    assert minutes(s["Time Waiting"]) > 0


def test_isotopes_summary_is_sum_of_jumps_with_thousands_separator():
    proc = run(EGGHELENDE, AHBAZON, "--range", "5")
    assert_ok(proc)
    lines = lines_of(proc)
    jumps, s = check_plan_structure(lines, EGGHELENDE, AHBAZON, 5)
    total_k = int(s["Isotopes Used"].rstrip("K").replace(",", ""))
    per_jump = sum(j[2] for j in jumps)
    # Either sum of per-jump ceilings or ceiling of the raw total.
    assert per_jump - len(jumps) + 1 <= total_k <= per_jump


# --------------------------------------------------------------------------
# Invalid inputs: no plan must be produced
# --------------------------------------------------------------------------

def assert_no_plan(proc):
    assert "SUMMARY:" not in proc.stdout
    assert "JUMP " not in proc.stdout
    assert "Traceback" not in proc.stderr


# Checkpoint 3: high-sec destinations are now planned (jump to a non-HS
# entry system, then gate in), see test_high_sec_destination.py.
@pytest.mark.parametrize("end", [
    "Kino VII - Moon 13 - Perun Clade Porevitium Vault",  # pochven
    "Zarzakh - Deathless Custodians - The Fulcrum",  # zarzakh
])
def test_invalid_end_station_security(end):
    proc = run(TURNUR, end)
    assert_no_plan(proc)


@pytest.mark.parametrize("start,end", [
    ("Turnur", ISBRABATA),  # system, not a station
    (TURNUR, "Isbrabata"),
    ("No Such Station", ISBRABATA),
    (TURNUR, "No Such Station"),
])
def test_start_and_end_must_be_stations(start, end):
    proc = run(start, end)
    assert_no_plan(proc)


@pytest.mark.parametrize("extra", [
    ["--range", "4"],
    ["--range", "11"],
    ["--fuel", "0"],
    ["--fuel", "10001"],
    ["--reduction", "-1"],
    ["--reduction", "101"],
])
def test_out_of_range_options_are_rejected(extra):
    proc = run(TURNUR, ISBRABATA, *extra)
    assert_no_plan(proc)


def test_unreachable_destination_produces_no_plan():
    # No chain of station systems within 5 LY links Jita to RF-GGF.
    proc = run(JITA, "RF-GGF V - Intaki Syndicate Academy", "--range", "5")
    assert_no_plan(proc)
    assert proc.returncode != 0


def test_long_route_respects_range_and_format():
    end = "RF-GGF V - Intaki Syndicate Academy"
    proc = run(JITA, end, "--range", "7")
    assert_ok(proc)
    jumps, s = check_plan_structure(lines_of(proc), JITA, end, 7)
    assert len(jumps) >= 3
    assert jumps[-1][1] == "RF-GGF"
