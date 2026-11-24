"""Acceptance tests for QA round 1 feedback.

Team decisions recorded by QA (they refine/supersede the specification):
  1. Mid-route, dock at the station whose name sorts first alphabetically
     among the stations in that system (the final DOCK is still --end).
  2. Route ranking: fewest jumps > smallest total LY > least waiting time >
     system names.
  3. Any route (including an 11-jump one) must print in well under 30 s.
"""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMAMAKE = "Amamake VI - Moon 2 - Nurtura Food Packaging"
MESYBIER = "Mesybier II - TransStellar Shipping Storage"
SISEIDE = "Siseide VIII - Expert Distribution Warehouse"
CE1R = "3-CE1R VIII - Moon 5 - Prosper Vault"
BG1LG = "B-G1LG VI - Moon 3 - True Power Mining Outpost"


def plan(start, end, *extra, timeout=55):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(SDE), *extra]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=timeout)


def lines(proc):
    return [l.rstrip() for l in proc.stdout.strip().splitlines()]


def expected(start, legs, summary):
    out = [f"START: {start}"]
    for jump, dock in legs:
        out += ["UNDOCK", jump, f"DOCK: {dock}"]
    cd, fat, iso, wait, ly = summary
    out += ["SUMMARY:",
            f"  End Cooldown: {cd}",
            f"  End Fatigue: {fat}",
            f"  Isotopes Used: {iso}",
            f"  Time Waiting: {wait}",
            f"  Total LY: {ly}"]
    return out


# ---------------------------------------------------------------------------
# 1. Intermediate dock = alphabetically first station in the system
# ---------------------------------------------------------------------------

def test_turnur_ahbazon_docks_at_alphabetically_first_station():
    proc = plan(TURNUR, AHBAZON)
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == expected(TURNUR, [
        ("JUMP 3.07 LY: Egghelende (31K isotopes)",
         "Egghelende IV - Moon 1 - FedMart Warehouse"),
        ("JUMP 7.16 LY: Ahbazon (72K isotopes)", AHBAZON),
    ], ("00:02", "00:21", "103K", "00:02", "10.22"))


MESY_R5_LEGS = [
    ("Fliet", "2.73", "Fliet III - Federal Defense Union Logistic Support"),
    ("Ignoitton", "4.86", "Ignoitton V - Moon 11 - Federal Freight Storage"),
    ("Auner", "4.58", "Auner V - Republic Fleet Logistic Support"),
    ("Siseide", "4.20", SISEIDE),
]


@pytest.mark.parametrize("extra,isos,summary", [
    (("--range", "5"), ["28K", "49K", "46K", "43K"],
     ("00:03", "00:31", "164K", "00:05", "16.38")),
    (("--range", "5", "--reduction", "90"), ["28K", "49K", "46K", "43K"],
     ("00:03", "00:31", "164K", "00:05", "16.38")),
    (("--range", "5", "--reduction", "0"), ["28K", "49K", "46K", "43K"],
     ("00:29", "05:00", "164K", "00:27", "16.38")),
    (("--range", "5", "--reduction", "0", "--fuel", "5000"),
     ["14K", "25K", "23K", "22K"],
     ("00:29", "05:00", "82K", "00:27", "16.38")),
], ids=["range5", "range5_red90", "range5_red0", "range5_red0_fuel5000"])
def test_mesybier_siseide_range5_docks(extra, isos, summary):
    proc = plan(MESYBIER, SISEIDE, *extra)
    assert proc.returncode == 0, proc.stderr
    legs = [(f"JUMP {ly} LY: {name} ({iso} isotopes)", dock)
            for (name, ly, dock), iso in zip(MESY_R5_LEGS, isos)]
    assert lines(proc) == expected(MESYBIER, legs, summary)


def test_mesybier_siseide_reduction90_docks_vimeini_first_station():
    proc = plan(MESYBIER, SISEIDE, "--reduction", "90")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == expected(MESYBIER, [
        ("JUMP 9.27 LY: Vimeini (93K isotopes)",
         "Vimeini VI - Moon 4 - TransStellar Shipping Storage"),
        ("JUMP 1.85 LY: Siseide (19K isotopes)", SISEIDE),
    ], ("00:02", "00:21", "112K", "00:02", "11.13"))


def test_jita_amamake_range6_docks_carrou_first_station():
    proc = plan(JITA, AMAMAKE, "--range", "6")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == expected(JITA, [
        ("JUMP 5.58 LY: Carrou (56K isotopes)",
         "Carrou III - Moon 7 - Federation Customs Logistic Support"),
        ("JUMP 4.65 LY: Auner (47K isotopes)",
         "Auner V - Republic Fleet Logistic Support"),
        ("JUMP 4.40 LY: Amamake (45K isotopes)", AMAMAKE),
    ], ("00:02", "00:28", "147K", "00:03", "14.62"))


# ---------------------------------------------------------------------------
# 2. Total LY ranks ahead of waiting time
# ---------------------------------------------------------------------------

def test_jita_amamake_reduction0_prefers_lower_total_ly():
    proc = plan(JITA, AMAMAKE, "--reduction", "0")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == expected(JITA, [
        ("JUMP 8.43 LY: Resbroko (85K isotopes)",
         "Resbroko I - Moon 7 - Republic Fleet Assembly Plant"),
        ("JUMP 4.32 LY: Amamake (44K isotopes)", AMAMAKE),
    ], ("00:09", "05:00", "128K", "00:10", "12.75"))


LONG_ROUTE = [
    ("8.11", "2RV-06", "82K", "2RV-06 VIII - Moon 11 - Jovian Directorate Treasury"),
    ("9.46", "X7-8IG", "95K", "X7-8IG VIII - Moon 9 - Jovian Directorate Treasury"),
    ("7.67", "FDZ4-A", "77K", "FDZ4-A IX - Moon 6 - Society of Conscious Thought School"),
    ("6.39", "Maila", "64K", "Maila III - Moon 1 - Caldari Funds Unlimited Depository"),
    ("9.41", "Turnur", "95K", "Turnur I - Republic Parliament Bureau (Damaged)"),
    ("7.71", "Arayar", "78K", "Arayar VII - Moon 16 - Emperor Family Bureau"),
    ("9.70", "Teshkat", "98K", "Teshkat V - Chemal Tech Factory"),
    ("5.92", "Saminer", "60K", "Saminer IX - TransStellar Shipping Storage"),
    ("9.95", "T-NNJZ", "100K", "T-NNJZ V - Moon 2 - True Creations Storage Bay"),
    ("9.54", "Y-4U62", "96K", "Y-4U62 V - Moon 1 - True Creations Shipyard"),
    ("3.81", "B-G1LG", "39K", BG1LG),
]
LONG_EXPECTED = expected(
    CE1R,
    [(f"JUMP {ly} LY: {name} ({iso} isotopes)", dock)
     for ly, name, iso, dock in LONG_ROUTE],
    ("00:28", "05:00", "877K", "02:20", "87.67"))


def test_long_route_fatigue_caps_prefers_lower_total_ly():
    proc = plan(CE1R, BG1LG, timeout=55)
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == LONG_EXPECTED


# ---------------------------------------------------------------------------
# 3. Performance: long routes must print in well under 30 seconds
# ---------------------------------------------------------------------------

def test_long_route_finishes_under_30_seconds():
    try:
        proc = plan(CE1R, BG1LG, timeout=30)
    except subprocess.TimeoutExpired:
        pytest.fail("11-jump route did not finish within 30 seconds")
    assert proc.returncode == 0, proc.stderr
    assert lines(proc) == LONG_EXPECTED
