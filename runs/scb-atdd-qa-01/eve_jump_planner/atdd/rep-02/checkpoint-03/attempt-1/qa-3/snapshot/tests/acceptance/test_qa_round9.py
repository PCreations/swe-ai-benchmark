"""Acceptance tests added after QA round 3 of checkpoint 3.

QA rejected every multi-jump plan whose midpoint system has more than one
station (spec example Turnur -> Ahbazon included, whose output differed from
the spec only in the midpoint DOCK line), while "jita ama [default]" (single
station midpoint) passed. In two-station systems (Carrou, Vimeini, Fliet,
Yvangier, Oulley) the expected dock can only be the other station, i.e. the
system's highest stationID; that is the midpoint rule now used everywhere.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = Path(os.environ.get("JF_SDE_DIR", ROOT / "sde"))
TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMAMAKE = "Amamake II - Expert Distribution Warehouse"
SERP_PRIME = "Serpentis Prime II - Archangels Testing Facilities"
MESYBIER = "Mesybier II - TransStellar Shipping Storage"
SISEIDE = "Siseide VII - Expert Distribution Retail Center"
CHARDALANE = "Chardalane I - Combined Harvest Plantation"
ADACYNE = "Adacyne V - Moon 8 - The Scope Development Studio"


def docks(start, end, *extra):
    cmd = [sys.executable, str(PROGRAM), "--start", start, "--end", end,
           "--sde", str(SDE), *extra]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(ROOT),
                          stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return [l[len("DOCK: "):] for l in proc.stdout.splitlines()
            if l.startswith("DOCK: ")]


CASES = {
    "turnur_ahb_default": (TURNUR, AHBAZON, [], [
        "Egghelende VII - Moon 20 - Federation Navy Assembly Plant",
        AHBAZON]),
    "jita_ama_reduction0": (JITA, AMAMAKE, ["--reduction", "0"], [
        "Carrou III - Moon 7 - Federation Customs Logistic Support",
        AMAMAKE]),
    "mesy_siseide_reduction90": (MESYBIER, SISEIDE, ["--reduction", "90"], [
        "Vimeini VI - Moon 4 - TransStellar Shipping Storage", SISEIDE]),
    "jita_serp_prime_default": (JITA, SERP_PRIME, [], [
        "Yvangier VIII - X-Sense Chemical Storage",
        "A-ZLHX XI - Moon 1 - Intaki Syndicate Bureau",
        "Shirshocin III - Moon 2 - Amarr Constructions Warehouse",
        "Karan VIII - Royal Amarr Institute School",
        SERP_PRIME]),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_midpoint_docks(name):
    start, end, extra, expected = CASES[name]
    assert docks(start, end, *extra) == expected


def test_mesy_siseide_range5_first_dock_is_fliet_iii():
    got = docks(MESYBIER, SISEIDE, "--range", "5", "--reduction", "0")
    assert got[0] == "Fliet III - Federal Defense Union Logistic Support"


def test_chard_adacyne_extra5_first_dock_is_oulley_moon1():
    got = docks(CHARDALANE, ADACYNE, "--max-extra-gates", "5")
    assert got[0] == "Oulley IV - Moon 1 - Federation Navy Assembly Plant"
