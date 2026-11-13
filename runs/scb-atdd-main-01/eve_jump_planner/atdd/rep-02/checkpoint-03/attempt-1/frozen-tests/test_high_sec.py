"""Acceptance tests for high-security (HS) destinations.

A JF cannot jump into HS. For an HS destination the route ends with a jump to
a station in a non-HS "entry" system that has a stargate leading into HS; the
pilot docks there, undocks and gates through HS to the destination::

    UNDOCK
    JUMP <d> LY: <Entry> (<n>K isotopes)
    DOCK: <entry station closest to the entry stargate>
    UNDOCK
    GO: <Entry> (<sec>) -> <HS 1> (<sec>) -> ... -> <Destination> (<sec>)
    DOCK: <end station>

Default: the entry with the fewest HS gates is used. ``--max-extra-gates N``
(``-gates N``) allows up to N extra HS gates if that gives an entry station
closer to its stargate. Preference order:
    gate distance > HS gates > jumps > waiting > total LY > lexicographic.

Expected values were derived from the SDE (stargate positions from
mapDenormalize, station positions from staStations, adjacency from
mapSolarSystemJumps).
"""
import re

import pytest

from test_jump_planner import (
    AURCEL_HS,
    ISBRABATA,
    TURNUR,
    lines_of,
    run,
)

ODETTE = "Odette VII - Moon 6 - Duvolle Laboratories Factory"
ADRALLEZOEN = "Adrallezoen II - Moon 1 - Freedom Extension Storage"  # sec 0.479 -> 0.5

EGG_NAVY = "Egghelende VII - Moon 20 - Federation Navy Assembly Plant"
EGG_FEDMART = "Egghelende IV - Moon 1 - FedMart Warehouse"
BASGERIN_V = "Basgerin V - Moon 1 - Federation Customs Testing Facilities"
DECON_VI = "Decon VI - Moon 10 - Federal Intelligence Office Assembly Plant"
ALACHENE_V = "Alachene V - Moon 2 - Combined Harvest Plantation"


def _norm(line):
    # Tolerate optional whitespace between a system name and "(sec)" in GO lines.
    if line.startswith("GO:"):
        return re.sub(r"\s*\(", " (", line)
    return line


def assert_exact(proc, expected):
    got = [_norm(ln) for ln in lines_of(proc)]
    exp = [ln.rstrip() for ln in expected.strip("\n").splitlines()]
    assert got == exp, "got:\n" + "\n".join(got) + "\n\nexpected:\n" + "\n".join(exp)


def summary(cd, fat, iso, wait, ly):
    return (
        "SUMMARY:\n"
        f"  End Cooldown: {cd}\n"
        f"  End Fatigue: {fat}\n"
        f"  Isotopes Used: {iso}\n"
        f"  Time Waiting: {wait}\n"
        f"  Total LY: {ly}"
    )


ODETTE_EXPECTED = f"""
START: {TURNUR}
UNDOCK
JUMP 3.07 LY: Egghelende (31K isotopes)
DOCK: {EGG_NAVY}
UNDOCK
GO: Egghelende (0.4) -> Odette (0.5)
DOCK: {ODETTE}
{summary("00:02", "00:14", "31K", "00:00", "3.07")}
"""

AURCEL_DEFAULT_EXPECTED = f"""
START: {TURNUR}
UNDOCK
JUMP 3.07 LY: Egghelende (31K isotopes)
DOCK: {EGG_FEDMART}
UNDOCK
GO: Egghelende (0.4) -> Aurcel (0.5)
DOCK: {AURCEL_HS}
{summary("00:02", "00:14", "31K", "00:00", "3.07")}
"""

# Basgerin's station is 25.7 AU from the Pulin gate (vs 51.0 AU for Egghelende
# -> Aurcel) but needs 5 HS gates (4 extra). Two 5-gate paths exist; the
# lexicographically smaller one goes through Chelien.
AURCEL_BASGERIN_EXPECTED = f"""
START: {TURNUR}
UNDOCK
JUMP 3.91 LY: Basgerin (40K isotopes)
DOCK: {BASGERIN_V}
UNDOCK
GO: Basgerin (0.4) -> Pulin (0.5) -> Chelien (0.7) -> Alles (0.8) -> Alillere (0.8) -> Aurcel (0.5)
DOCK: {AURCEL_HS}
{summary("00:02", "00:14", "40K", "00:00", "3.91")}
"""

ADRALLEZOEN_DEFAULT_EXPECTED = f"""
START: {TURNUR}
UNDOCK
JUMP 3.07 LY: Egghelende (31K isotopes)
DOCK: {EGG_FEDMART}
UNDOCK
GO: Egghelende (0.4) -> Jel (0.6) -> Ardallabier (0.7) -> Ardene (0.6) -> Adrallezoen (0.5)
DOCK: {ADRALLEZOEN}
{summary("00:02", "00:14", "31K", "00:00", "3.07")}
"""

ADRALLEZOEN_DECON_EXPECTED = f"""
START: {TURNUR}
UNDOCK
JUMP 7.27 LY: Decon (73K isotopes)
DOCK: {DECON_VI}
UNDOCK
GO: Decon (0.4) -> Balle (0.5) -> Vylade (0.8) -> Ainaille (0.8) -> Caretyn (0.8) -> Brapelille (0.7) -> Adrallezoen (0.5)
DOCK: {ADRALLEZOEN}
{summary("00:02", "00:18", "73K", "00:00", "7.27")}
"""

ADRALLEZOEN_ALACHENE_EXPECTED = f"""
START: {TURNUR}
UNDOCK
JUMP 6.96 LY: Alachene (70K isotopes)
DOCK: {ALACHENE_V}
UNDOCK
GO: Alachene (0.3) -> Atlanins (0.6) -> Vaurent (0.6) -> Marosier (0.6) -> Lirsautton (0.8) -> Ardallabier (0.7) -> Ardene (0.6) -> Adrallezoen (0.5)
DOCK: {ADRALLEZOEN}
{summary("00:02", "00:17", "70K", "00:00", "6.96")}
"""


# ---------------------------------------------------------------- default behaviour


def test_high_sec_destination_is_accepted():
    proc = run(TURNUR, ODETTE)
    assert proc.returncode == 0, proc.stderr
    assert "SUMMARY:" in proc.stdout


def test_high_sec_single_gate_docks_at_station_closest_to_gate():
    # Egghelende has 5 stations; the Federation Navy Assembly Plant is the one
    # closest to the Odette stargate (not the alphabetically first one).
    assert_exact(run(TURNUR, ODETTE), ODETTE_EXPECTED)


def test_high_sec_single_gate_aurcel():
    assert_exact(run(TURNUR, AURCEL_HS), AURCEL_DEFAULT_EXPECTED)


def test_security_rounding_to_high_sec_destination_multi_gate():
    # Adrallezoen (0.479) rounds to 0.5 -> treated as HS. Nearest entry is
    # Egghelende via Jel (4 gates); two 4-gate paths exist, Ardene < Brapelille.
    assert_exact(run(TURNUR, ADRALLEZOEN), ADRALLEZOEN_DEFAULT_EXPECTED)


def test_go_line_appears_once_after_last_dock():
    lines = [_norm(ln) for ln in lines_of(run(TURNUR, ADRALLEZOEN))]
    go = [i for i, ln in enumerate(lines) if ln.startswith("GO:")]
    assert len(go) == 1, "\n".join(lines)
    i = go[0]
    assert lines[i - 1] == "UNDOCK"
    assert lines[i - 2].startswith("DOCK: Egghelende")
    assert lines[i + 1] == f"DOCK: {ADRALLEZOEN}"
    assert lines[i + 2] == "SUMMARY:"


# ---------------------------------------------------------------- --max-extra-gates


def test_max_extra_gates_zero_matches_default():
    assert_exact(run(TURNUR, AURCEL_HS, "--max-extra-gates", 0), AURCEL_DEFAULT_EXPECTED)


def test_max_extra_gates_too_small_keeps_nearest_entry():
    # Basgerin needs 4 extra gates; 3 is not enough.
    assert_exact(run(TURNUR, AURCEL_HS, "--max-extra-gates", 3), AURCEL_DEFAULT_EXPECTED)


def test_max_extra_gates_allows_closer_station():
    assert_exact(run(TURNUR, AURCEL_HS, "--max-extra-gates", 4), AURCEL_BASGERIN_EXPECTED)


def test_short_flag_gates():
    assert_exact(run(TURNUR, AURCEL_HS, "-gates", 4), AURCEL_BASGERIN_EXPECTED)


def test_max_extra_gates_one_still_default_for_adrallezoen():
    assert_exact(run(TURNUR, ADRALLEZOEN, "--max-extra-gates", 1), ADRALLEZOEN_DEFAULT_EXPECTED)


def test_max_extra_gates_two_picks_decon():
    # Decon (6 gates, 19.8 AU from gate) beats Egghelende (4 gates, 46.3 AU).
    assert_exact(run(TURNUR, ADRALLEZOEN, "--max-extra-gates", 2), ADRALLEZOEN_DECON_EXPECTED)


def test_max_extra_gates_distance_beats_gate_count():
    # With 3 extra gates Alachene (7 gates, station ~0.001 AU from the gate)
    # beats Decon (6 gates, 19.8 AU): gate distance has priority over gates.
    assert_exact(run(TURNUR, ADRALLEZOEN, "-gates", 3), ADRALLEZOEN_ALACHENE_EXPECTED)


def test_max_extra_gates_ignored_for_low_sec_destination():
    base = lines_of(run(TURNUR, ISBRABATA))
    with_flag = lines_of(run(TURNUR, ISBRABATA, "--max-extra-gates", 5))
    assert base == with_flag
    assert not any(ln.startswith("GO:") for ln in with_flag)
