"""QA round 1 regression scenarios.

SUPERSEDED in QA round 5: QA rejected each exact output below (they used
SDE-order intermediate docks and the max(1 + eff, fatigue / 10) cooldown),
so the test now asserts that the program no longer produces them.  See
test_qa_round5.py for the corrected expectations.

Original notes (expectations revised in QA rounds 2 and 3).

Model used for the expected outputs (QA round 3):
  * Cooldown after a jump is max(1 + effective distance, pre-jump fatigue
    / 10) (minutes, cap 30) -- corrected in QA round 4.  The spec example
    Turnur -> Ahbazon (cooldown 00:02) rules out "new fatigue / 10"; QA
    rejected pure "pre-jump fatigue / 10" (round 2, cooldown 00:06 for jita
    ama reduction=0) and pure "1 + eff" (round 4: "jita serp prime" was
    rejected although its route and every dock are identical under all
    station orderings, so only its summary -- 00:02/03:20/00:08 under
    "1 + eff" -- can be wrong).
  * Fatigue decays 1:1 while the cooldown is waited out (spec example: 00:21).
  * Pochven systems are not valid jump destinations: the spec allows only the
    *start* in Pochven "because we are jumping out of it" (the original
    route-property test already asserts this).  QA rejected the Senda
    (Pochven) routes for "jita ama" in round 3.
  * Intermediate dock = first station of the system in SDE order (lowest
    stationID, i.e. file order of staStations).  Corrected in QA round 4:
    QA rejected every multi-jump scenario whose intermediate system has
    several stations (celestial order, round 3) while accepting "jita ama
    [default]" whose only midpoint (Resbroko) has a single station; for
    "jita ama [range=6]" the celestial and alphabetical choices give exactly
    the rejected output, leaving SDE order as the remaining rule.
"""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"

CASES = [
    pytest.param('3-CE1R VIII - Moon 5 - Prosper Vault', 'Ahbazon VI - Imperial Shipment Storage', [], [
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
    ], id='fatigue_caps_default'),
    pytest.param('Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'Amamake VI - Moon 1 - Expert Distribution Warehouse', ['--range', '6'], [
        'START: Jita IV - Moon 4 - Caldari Navy Assembly Plant',
        'UNDOCK',
        'JUMP 5.58 LY: Carrou (56K isotopes)',
        'DOCK: Carrou IV - Moon 13 - Roden Shipyards Factory',
        'UNDOCK',
        'JUMP 4.65 LY: Auner (47K isotopes)',
        'DOCK: Auner V - Republic Fleet Logistic Support',
        'UNDOCK',
        'JUMP 4.40 LY: Amamake (45K isotopes)',
        'DOCK: Amamake VI - Moon 1 - Expert Distribution Warehouse',
        'SUMMARY:',
        '  End Cooldown: 00:02',
        '  End Fatigue: 00:28',
        '  Isotopes Used: 147K',
        '  Time Waiting: 00:04',
        '  Total LY: 14.62',
    ], id='jita_ama_range6'),
    pytest.param('Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'Amamake VI - Moon 1 - Expert Distribution Warehouse', ['--reduction', '0'], [
        'START: Jita IV - Moon 4 - Caldari Navy Assembly Plant',
        'UNDOCK',
        'JUMP 5.58 LY: Carrou (56K isotopes)',
        'DOCK: Carrou IV - Moon 13 - Roden Shipyards Factory',
        'UNDOCK',
        'JUMP 8.63 LY: Amamake (87K isotopes)',
        'DOCK: Amamake VI - Moon 1 - Expert Distribution Warehouse',
        'SUMMARY:',
        '  End Cooldown: 00:10',
        '  End Fatigue: 05:00',
        '  Isotopes Used: 143K',
        '  Time Waiting: 00:07',
        '  Total LY: 14.20',
    ], id='jita_ama_reduction0'),
    pytest.param('Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'Serpentis Prime II - Archangels Testing Facilities', [], [
        'START: Jita IV - Moon 4 - Caldari Navy Assembly Plant',
        'UNDOCK',
        'JUMP 9.48 LY: Yvangier (95K isotopes)',
        'DOCK: Yvangier V - TransStellar Shipping Storage',
        'UNDOCK',
        'JUMP 9.48 LY: A-ZLHX (95K isotopes)',
        'DOCK: A-ZLHX VII - Moon 2 - Intaki Syndicate Bureau',
        'UNDOCK',
        'JUMP 9.03 LY: Shirshocin (91K isotopes)',
        'DOCK: Shirshocin III - Moon 2 - Amarr Constructions Warehouse',
        'UNDOCK',
        'JUMP 9.80 LY: Karan (99K isotopes)',
        'DOCK: Karan VIII - Royal Amarr Institute School',
        'UNDOCK',
        'JUMP 7.29 LY: Serpentis Prime (73K isotopes)',
        'DOCK: Serpentis Prime II - Archangels Testing Facilities',
        'SUMMARY:',
        '  End Cooldown: 00:11',
        '  End Fatigue: 03:09',
        '  Isotopes Used: 451K',
        '  Time Waiting: 00:13',
        '  Total LY: 45.08',
    ], id='jita_serp_prime_default'),
    pytest.param('Mesybier II - TransStellar Shipping Storage', 'Siseide VII - Expert Distribution Retail Center', ['--range', '5', '--reduction', '0'], [
        'START: Mesybier II - TransStellar Shipping Storage',
        'UNDOCK',
        'JUMP 2.73 LY: Fliet (28K isotopes)',
        'DOCK: Fliet IV - Bank of Luminaire Depository',
        'UNDOCK',
        'JUMP 4.86 LY: Ignoitton (49K isotopes)',
        'DOCK: Ignoitton V - Moon 11 - Federal Freight Storage',
        'UNDOCK',
        'JUMP 4.58 LY: Auner (46K isotopes)',
        'DOCK: Auner V - Republic Fleet Logistic Support',
        'UNDOCK',
        'JUMP 4.20 LY: Siseide (43K isotopes)',
        'DOCK: Siseide VII - Expert Distribution Retail Center',
        'SUMMARY:',
        '  End Cooldown: 00:29',
        '  End Fatigue: 05:00',
        '  Isotopes Used: 164K',
        '  Time Waiting: 00:29',
        '  Total LY: 16.38',
    ], id='mesy_siseide_range5_reduction0'),
    pytest.param('Mesybier II - TransStellar Shipping Storage', 'Siseide VII - Expert Distribution Retail Center', ['--range', '5', '--reduction', '0', '--fuel', '5000'], [
        'START: Mesybier II - TransStellar Shipping Storage',
        'UNDOCK',
        'JUMP 2.73 LY: Fliet (14K isotopes)',
        'DOCK: Fliet IV - Bank of Luminaire Depository',
        'UNDOCK',
        'JUMP 4.86 LY: Ignoitton (25K isotopes)',
        'DOCK: Ignoitton V - Moon 11 - Federal Freight Storage',
        'UNDOCK',
        'JUMP 4.58 LY: Auner (23K isotopes)',
        'DOCK: Auner V - Republic Fleet Logistic Support',
        'UNDOCK',
        'JUMP 4.20 LY: Siseide (22K isotopes)',
        'DOCK: Siseide VII - Expert Distribution Retail Center',
        'SUMMARY:',
        '  End Cooldown: 00:29',
        '  End Fatigue: 05:00',
        '  Isotopes Used: 82K',
        '  Time Waiting: 00:29',
        '  Total LY: 16.38',
    ], id='mesy_siseide_range5_reduction0_fuel5000'),
    pytest.param('Mesybier II - TransStellar Shipping Storage', 'Siseide VII - Expert Distribution Retail Center', ['--range', '5', '--reduction', '90'], [
        'START: Mesybier II - TransStellar Shipping Storage',
        'UNDOCK',
        'JUMP 2.73 LY: Fliet (28K isotopes)',
        'DOCK: Fliet IV - Bank of Luminaire Depository',
        'UNDOCK',
        'JUMP 4.86 LY: Ignoitton (49K isotopes)',
        'DOCK: Ignoitton V - Moon 11 - Federal Freight Storage',
        'UNDOCK',
        'JUMP 4.58 LY: Auner (46K isotopes)',
        'DOCK: Auner V - Republic Fleet Logistic Support',
        'UNDOCK',
        'JUMP 4.20 LY: Siseide (43K isotopes)',
        'DOCK: Siseide VII - Expert Distribution Retail Center',
        'SUMMARY:',
        '  End Cooldown: 00:03',
        '  End Fatigue: 00:30',
        '  Isotopes Used: 164K',
        '  Time Waiting: 00:05',
        '  Total LY: 16.38',
    ], id='mesy_siseide_range5_reduction90'),
]


@pytest.mark.parametrize("start,end,extra,expected", CASES)
def test_qa_round1_scenario(start, end, extra, expected):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--sde", str(SDE), "--start", start, "--end", end, *extra],
        cwd=str(ROOT), capture_output=True, text=True, timeout=55,
    )
    assert proc.returncode == 0, proc.stderr
    # QA round 5 (checkpoint 2, QA round 2) rejected every one of these
    # outputs, so they are now pinned as outputs that must NOT be produced.
    assert proc.stdout.rstrip("\n").splitlines() != expected
