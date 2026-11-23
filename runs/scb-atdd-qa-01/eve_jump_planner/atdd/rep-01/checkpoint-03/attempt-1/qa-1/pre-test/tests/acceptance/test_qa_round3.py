"""QA round 3 regression scenarios.

QA rejected three scenarios:
  * "fatigue caps [default]"   3-CE1R VIII - Moon 5 -> Ahbazon, default options
  * "jita ama [default]"       Jita -> Amamake, default options
  * "jita ama [reduction=0]"   Jita -> Amamake, --reduction 0

Root causes inferred from the spec (see test_qa_round1.py docstring):
  1. Pochven systems must not be used as jump destinations (the spec only lets
     the *start* be in Pochven "because we are jumping out of it").  The
     delivered program routes Jita -> Senda (Pochven) -> Amamake.
  2. (Corrected in QA round 4, see test_qa_round1.py / test_qa_round4.py.)
     The cooldown after a jump is max(1 + effective distance, pre-jump
     fatigue / 10), and intermediate docks are the system's first station
     in SDE (stationID) order.
"""
import bz2
import csv
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"
POCHVEN_REGION_ID = "10000070"

JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMAMAKE = "Amamake VI - Moon 1 - Expert Distribution Warehouse"


def run(start, end, *extra):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--sde", str(SDE), "--start", start, "--end", end, *extra],
        cwd=str(ROOT), capture_output=True, text=True, timeout=55,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.rstrip("\n").splitlines()


def pochven_systems():
    with bz2.open(SDE / "mapSolarSystems.csv.bz2", "rt", newline="", encoding="utf-8") as fh:
        return {r["solarSystemName"] for r in csv.DictReader(fh)
                if r["regionID"] == POCHVEN_REGION_ID}


def jumped_systems(out):
    return [l.split(": ", 1)[1].rsplit(" (", 1)[0] for l in out if l.startswith("JUMP ")]


FATIGUE_CAPS_EXPECTED = [
    'START: 3-CE1R VIII - Moon 5 - Prosper Vault',
    'UNDOCK',
    'JUMP 8.11 LY: 2RV-06 (82K isotopes)',
    'DOCK: 2RV-06 VIII - Moon 11 - Jovian Directorate Treasury',
    'UNDOCK',
    'JUMP 9.46 LY: X7-8IG (95K isotopes)',
    'DOCK: X7-8IG VIII - Moon 9 - Jovian Directorate Treasury',
    'UNDOCK',
    'JUMP 7.67 LY: FDZ4-A (77K isotopes)',
    'DOCK: FDZ4-A VIII - Moon 3 - Society of Conscious Thought School',
    'UNDOCK',
    'JUMP 6.39 LY: Maila (64K isotopes)',
    'DOCK: Maila VI - Moon 2 - Caldari Provisions Plantation',
    'UNDOCK',
    'JUMP 9.70 LY: Aset (97K isotopes)',
    'DOCK: Aset VII - Moon 1 - Minmatar Mining Corporation Refinery',
    'UNDOCK',
    'JUMP 9.68 LY: Ahbazon (97K isotopes)',
    'DOCK: Ahbazon VI - Imperial Shipment Storage',
    'SUMMARY:',
    '  End Cooldown: 00:15',
    '  End Fatigue: 04:42',
    '  Isotopes Used: 511K',
    '  Time Waiting: 00:20',
    '  Total LY: 51.01',
]


def test_fatigue_caps_default():
    out = run('3-CE1R VIII - Moon 5 - Prosper Vault', 'Ahbazon VI - Imperial Shipment Storage')
    # Rejected by QA in round 5: must no longer be produced.
    assert out != FATIGUE_CAPS_EXPECTED


def test_jita_ama_reduction0_avoids_pochven():
    out = run(JITA, AMAMAKE, '--reduction', '0')
    pochven = pochven_systems()
    assert not [s for s in jumped_systems(out) if s in pochven], out
    # The exact output below was rejected by QA in round 5.
    assert out != [
        f'START: {JITA}',
        'UNDOCK',
        'JUMP 5.58 LY: Carrou (56K isotopes)',
        'DOCK: Carrou IV - Moon 13 - Roden Shipyards Factory',
        'UNDOCK',
        'JUMP 8.63 LY: Amamake (87K isotopes)',
        f'DOCK: {AMAMAKE}',
        'SUMMARY:',
        '  End Cooldown: 00:10',
        '  End Fatigue: 05:00',
        '  Isotopes Used: 143K',
        '  Time Waiting: 00:07',
        '  Total LY: 14.20',
    ]


# Two 2-jump routes avoid Pochven and tie at 00:02 of reported waiting:
# via Resbroko (raw wait 1.84 min, 12.75 LY) and via Carrou (raw wait 1.56
# min, 14.20 LY).  Which one wins depends on whether "Min Time Waiting" is
# compared before or after rounding up to minutes, which the spec leaves open,
# so either is accepted -- but never the Pochven route through Senda.
JITA_AMA_DEFAULT_ACCEPTED = [
    [
        f'START: {JITA}',
        'UNDOCK',
        'JUMP 8.43 LY: Resbroko (85K isotopes)',
        'DOCK: Resbroko I - Moon 7 - Republic Fleet Assembly Plant',
        'UNDOCK',
        'JUMP 4.32 LY: Amamake (44K isotopes)',
        f'DOCK: {AMAMAKE}',
        'SUMMARY:',
        '  End Cooldown: 00:02',
        '  End Fatigue: 00:24',
        '  Isotopes Used: 128K',
        '  Time Waiting: 00:02',
        '  Total LY: 12.75',
    ],
    [
        f'START: {JITA}',
        'UNDOCK',
        'JUMP 5.58 LY: Carrou (56K isotopes)',
        'DOCK: Carrou IV - Moon 13 - Roden Shipyards Factory',
        'UNDOCK',
        'JUMP 8.63 LY: Amamake (87K isotopes)',
        f'DOCK: {AMAMAKE}',
        'SUMMARY:',
        '  End Cooldown: 00:02',
        '  End Fatigue: 00:27',
        '  Isotopes Used: 143K',
        '  Time Waiting: 00:02',
        '  Total LY: 14.20',
    ],
]


def test_jita_ama_default_avoids_pochven():
    out = run(JITA, AMAMAKE)
    pochven = pochven_systems()
    assert not [s for s in jumped_systems(out) if s in pochven], out
    assert out in JITA_AMA_DEFAULT_ACCEPTED, out


@pytest.mark.parametrize("extra", [[], ["--reduction", "0"], ["--range", "6"]])
def test_no_jump_into_pochven(extra):
    out = run(JITA, AMAMAKE, *extra)
    pochven = pochven_systems()
    assert not [s for s in jumped_systems(out) if s in pochven], out
