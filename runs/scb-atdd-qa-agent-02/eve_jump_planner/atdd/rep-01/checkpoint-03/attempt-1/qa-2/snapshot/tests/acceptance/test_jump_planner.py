"""Acceptance tests for did_he_say_jump.py (Jump Freighter route planner).

Only the public CLI interface is exercised.
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
ISBRABATA = "Isbrabata VII - Boundless Creation Factory"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
ERUKA = "Eruka II - Propel Dynamics Warehouse"


def run(*args, timeout=55):
    cmd = [sys.executable, str(PROGRAM), *args]
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def plan(start, end, *extra):
    return run("--start", start, "--end", end, "--sde", str(SDE), *extra)


def lines(proc):
    return [l.rstrip() for l in proc.stdout.strip().splitlines()]


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

def test_example_single_jump_exact_output():
    proc = plan(TURNUR, ISBRABATA)
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == [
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
    proc = plan(TURNUR, AHBAZON)
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    assert len(out) == 13, proc.stdout
    assert out[0] == f"START: {TURNUR}"
    assert out[1] == "UNDOCK"
    assert out[2] == "JUMP 3.07 LY: Egghelende (31K isotopes)"
    # The station picked inside the midpoint system is not fully specified
    # by the SDE in this workspace; it must be a station in Egghelende.
    assert out[3].startswith("DOCK: Egghelende "), out[3]
    assert out[4] == "UNDOCK"
    assert out[5] == "JUMP 7.16 LY: Ahbazon (72K isotopes)"
    assert out[6:] == [
        f"DOCK: {AHBAZON}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:21",
        "  Isotopes Used: 103K",
        "  Time Waiting: 00:02",
        "  Total LY: 10.22",
    ]


def test_default_arguments_match_explicit_defaults():
    default = plan(TURNUR, AHBAZON)
    explicit = plan(TURNUR, AHBAZON, "--range", "10", "--fuel", "10000",
                    "--reduction", "90")
    assert default.returncode == 0, default.stderr
    assert explicit.returncode == 0, explicit.stderr
    assert default.stdout == explicit.stdout


def test_output_is_deterministic():
    a = plan(TURNUR, AHBAZON)
    b = plan(TURNUR, AHBAZON)
    assert a.returncode == 0 and b.returncode == 0
    assert a.stdout == b.stdout


# ---------------------------------------------------------------------------
# Start in high sec is allowed (jumping out of it)
# ---------------------------------------------------------------------------

def test_start_in_high_sec_is_allowed():
    proc = plan(JITA, ERUKA)
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == [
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


def test_start_in_pochven_is_allowed():
    # Kino is in Pochven; we can jump out of it. Only check it plans a route.
    proc = plan("Kino VII - Moon 13 - Perun Clade Porevitium Vault", AHBAZON,
                "--range", "10")
    # Route may or may not exist; it must not be rejected as an invalid start.
    if proc.returncode == 0:
        out = lines(proc)
        assert out[0] == "START: Kino VII - Moon 13 - Perun Clade Porevitium Vault"
        assert out[-6] == "SUMMARY:"
        assert out[-7] == f"DOCK: {AHBAZON}"


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------

def test_fuel_option_scales_isotopes_and_rounds_up_to_thousands():
    proc = plan(TURNUR, ISBRABATA, "--fuel", "500")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    assert out[2] == "JUMP 0.95 LY: Isbrabata (1K isotopes)"
    assert "  Isotopes Used: 1K" in out


def test_fuel_option_other_value():
    proc = plan(JITA, ERUKA, "--fuel", "1234")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    assert out[2] == "JUMP 4.53 LY: Eruka (6K isotopes)"
    assert "  Isotopes Used: 6K" in out


def test_reduction_zero_single_jump():
    proc = plan(TURNUR, ISBRABATA, "--reduction", "0")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc)[4:] == [
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:20",
        "  Isotopes Used: 10K",
        "  Time Waiting: 00:00",
        "  Total LY: 0.95",
    ]


def test_reduction_fifty_single_jump():
    proc = plan(TURNUR, ISBRABATA, "--reduction", "50")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    assert "  End Fatigue: 00:15" in out
    assert "  End Cooldown: 00:02" in out
    assert "  Time Waiting: 00:00" in out


def test_reduction_zero_two_jumps_hours_formatting():
    proc = plan(TURNUR, AHBAZON, "--reduction", "0")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    # QA round 1 team decision: total LY ranks ahead of waiting time, so the
    # 10.22 LY Egghelende route beats the 10.25 LY Isbrabata route here.
    assert out[2] == "JUMP 3.07 LY: Egghelende (31K isotopes)"
    assert out[3].startswith("DOCK: Egghelende "), out[3]
    assert out[5] == "JUMP 7.16 LY: Ahbazon (72K isotopes)"
    assert out[6] == f"DOCK: {AHBAZON}"
    assert out[7] == "SUMMARY:"
    assert out[8] == "  End Cooldown: 00:04"
    assert out[9] == "  End Fatigue: 04:59"
    assert out[10] == "  Isotopes Used: 103K"
    assert out[11] == "  Time Waiting: 00:05"
    assert out[12] == "  Total LY: 10.22"


def test_range_seven_changes_midpoint():
    proc = plan(TURNUR, AHBAZON, "--range", "7")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    assert len(out) == 13, proc.stdout
    assert out[2] == "JUMP 3.94 LY: Ravarin (40K isotopes)"
    assert out[3].startswith("DOCK: Ravarin "), out[3]
    assert out[5] == "JUMP 6.58 LY: Ahbazon (66K isotopes)"
    assert out[6:] == [
        f"DOCK: {AHBAZON}",
        "SUMMARY:",
        "  End Cooldown: 00:02",
        "  End Fatigue: 00:21",
        "  Isotopes Used: 106K",
        "  Time Waiting: 00:02",
        "  Total LY: 10.52",
    ]


def test_range_limits_every_jump():
    proc = plan(TURNUR, AHBAZON, "--range", "5")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    jumps = [l for l in out if l.startswith("JUMP ")]
    assert len(jumps) >= 3
    for j in jumps:
        m = re.match(r"JUMP (\d+\.\d\d) LY: (.+) \((\d[\d,]*)K isotopes\)$", j)
        assert m, j
        assert float(m.group(1)) <= 5.0
    assert jumps[-1].split(": ", 1)[1].startswith("Ahbazon ")
    assert out[0] == f"START: {TURNUR}"
    # UNDOCK / JUMP / DOCK structure
    body = out[1:-6]
    assert len(body) == 3 * len(jumps)
    for i in range(len(jumps)):
        assert body[3 * i] == "UNDOCK"
        assert body[3 * i + 1].startswith("JUMP ")
        assert body[3 * i + 2].startswith("DOCK: ")
    assert body[-1] == f"DOCK: {AHBAZON}"
    assert out[-6] == "SUMMARY:"
    for l, key in zip(out[-5:], ["End Cooldown", "End Fatigue",
                                 "Isotopes Used", "Time Waiting", "Total LY"]):
        assert l.startswith(f"  {key}: "), l
    for l in out[-5:-3] + out[-2:-1]:
        assert re.fullmatch(r"  [A-Za-z ]+: \d\d:\d\d", l), l
    assert re.fullmatch(r"  Isotopes Used: \d{1,3}(,\d{3})*K", out[-3])
    assert re.fullmatch(r"  Total LY: \d+\.\d\d", out[-1])


# ---------------------------------------------------------------------------
# Invalid inputs
# ---------------------------------------------------------------------------

def assert_rejected(proc):
    assert proc.returncode != 0, proc.stdout
    assert "SUMMARY:" not in proc.stdout


def test_end_in_high_sec_now_accepted():
    # Checkpoint 3: high-sec destinations are reached via a gate entrance.
    proc = plan(TURNUR, JITA)
    assert proc.returncode == 0, proc.stderr
    assert "SUMMARY:" in proc.stdout


def test_end_in_system_rounding_to_high_sec_now_accepted():
    # Malpara security 0.474 rounds to 0.5 -> high sec, now a valid end.
    proc = plan(TURNUR, "Malpara II - CBD Corporation Storage")
    assert proc.returncode == 0, proc.stderr
    assert "SUMMARY:" in proc.stdout


def test_end_in_pochven_rejected():
    assert_rejected(
        plan(TURNUR, "Kino VII - Moon 13 - Perun Clade Porevitium Vault"))


def test_end_in_zarzakh_rejected():
    assert_rejected(
        plan(TURNUR, "Zarzakh - Deathless Custodians - The Fulcrum"))


def test_end_not_a_station_rejected():
    assert_rejected(plan(TURNUR, "Ahbazon"))


def test_start_not_a_station_rejected():
    assert_rejected(plan("Turnur", ISBRABATA))


def test_unknown_station_rejected():
    assert_rejected(plan("No Such Station Anywhere", ISBRABATA))


@pytest.mark.parametrize("value", ["4", "11"])
def test_range_out_of_bounds_rejected(value):
    assert_rejected(plan(TURNUR, ISBRABATA, "--range", value))


@pytest.mark.parametrize("value", ["0", "10001"])
def test_fuel_out_of_bounds_rejected(value):
    assert_rejected(plan(TURNUR, ISBRABATA, "--fuel", value))


@pytest.mark.parametrize("value", ["-1", "101"])
def test_reduction_out_of_bounds_rejected(value):
    assert_rejected(plan(TURNUR, ISBRABATA, "--reduction", value))
