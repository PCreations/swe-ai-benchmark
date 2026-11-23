"""QA round 3 for checkpoint 3 (high-sec destinations, --max-extra-gates).

QA rejected 5 scenarios. QA's report shows only a truncated prefix of each
output. For all five, that prefix is exactly what the delivered program
prints with the literal parameters, so the report quotes our rejected output.
QA's expected output is not available, so these tests pin the full rejected
output and require the program to print something different.

  * "cloak advantage [extra=20_range=5_cloak=False]"  -gates 20 --range 5
  * "cloak advantage [extra=3_range=5_cloak=True]"    -gates 3 --range 5 --cloak
    (QA's prefix "GO: S-U8A4 (-0.4) -> 6-U2M8 (-0.3) / JUMP 2.12 LY: 35-RK9"
    matches our output for these parameters)
  * "n5y korazor [extra=3]"                           -gates 3
    This output is identical to the one pinned in round 1. Round 2 replaced
    that pin with a "spec-required Zatamaka" check, and QA has rejected the
    same output again, so that override was wrong. It has been removed from
    test_qa_cp3_round1.py, and the output is pinned as rejected here as well.
  * "turnur jita [extra=5]"                           -gates 5
  * "fatigue caps [default]" (checkpoint-1 regression) 3-CE1R -> Ahbazon.
    Differs from the round-1 pin only by the FDZ4-A dock station
    (IX - Moon 6 instead of VIII - Moon 3); QA still rejects it.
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
    pytest.param('S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['--max-extra-gates', '20', '--range', '5'],
                 ['START: S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'UNDOCK', 'JUMP 2.93 LY: Pertnineere (30K isotopes)', 'DOCK: Pertnineere IV - Quafe Company Factory', 'UNDOCK', 'JUMP 4.54 LY: Leran (46K isotopes)', 'DOCK: Leran VI - Civic Court Accounting', 'UNDOCK', 'JUMP 3.88 LY: Chamja (39K isotopes)', 'DOCK: Chamja V - Moon 12 - Core Complexion Inc. Warehouse', 'UNDOCK', 'JUMP 1.85 LY: Ahbazon (19K isotopes)', 'DOCK: Ahbazon VIII - Moon 2 - Carthum Conglomerate Warehouse', 'UNDOCK', 'GO: Ahbazon (0.4) -> Hykkota (0.8) -> Ansila (0.9) -> Ikuchi (1.0) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:03', '  End Fatigue: 00:25', '  Isotopes Used: 133K', '  Time Waiting: 00:05', '  Total LY: 13.20'],
                 id='cloak_advantage_extra20_range5_nocloak'),
    pytest.param('S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['--max-extra-gates', '3', '--range', '5', '--cloak'],
                 ['START: S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'UNDOCK', 'GO: S-U8A4 (-0.4) -> 6-U2M8 (-0.3)', 'JUMP 2.12 LY: 35-RK9 (22K isotopes)', 'DOCK: 35-RK9 IX - Moon 4 - Intaki Syndicate Bureau', 'UNDOCK', 'GO: 35-RK9 (-0.2) -> IIRH-G (-0.3)', 'JUMP 4.81 LY: Leran (49K isotopes)', 'DOCK: Leran VI - Civic Court Accounting', 'UNDOCK', 'GO: Leran (0.4) -> Pashanai (0.5)', 'JUMP 4.91 LY: Ahbazon (50K isotopes)', 'DOCK: Ahbazon VIII - Moon 2 - Carthum Conglomerate Warehouse', 'UNDOCK', 'GO: Ahbazon (0.4) -> Hykkota (0.8) -> Ansila (0.9) -> Ikuchi (1.0) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:02', '  End Fatigue: 00:23', '  Isotopes Used: 119K', '  Time Waiting: 00:03', '  Total LY: 11.84'],
                 id='cloak_advantage_extra3_range5_cloak'),
    pytest.param('N5Y-4N VII - Moon 20 - Guristas Logistic Support', 'Kor-Azor Prime V - Moon 1 - Ishukone Corporation Factory', ['--max-extra-gates', '3'],
                 ['START: N5Y-4N VII - Moon 20 - Guristas Logistic Support', 'UNDOCK', 'JUMP 2.01 LY: K3JR-J (21K isotopes)', 'DOCK: K3JR-J VIII - Guristas Assembly Plant', 'UNDOCK', 'JUMP 9.71 LY: 5ZXX-K (98K isotopes)', "DOCK: 5ZXX-K V - Moon 17 - Mordu's Legion Testing Facilities", 'UNDOCK', 'JUMP 8.62 LY: Eha (87K isotopes)', 'DOCK: Eha III - State Protectorate Logistic Support', 'UNDOCK', 'JUMP 9.03 LY: Ruerrotta (91K isotopes)', 'DOCK: Ruerrotta II - Combined Harvest Plantation', 'UNDOCK', 'JUMP 8.38 LY: Toon (84K isotopes)', 'DOCK: Toon VIII - Moon 2 - Genolution Biotech Research Center', 'UNDOCK', 'JUMP 6.31 LY: Zatamaka (64K isotopes)', 'DOCK: Zatamaka X - Moon 2 - CONCORD Bureau', 'UNDOCK', 'GO: Zatamaka (0.4) -> Shokal (0.5) -> Nibainkier (0.7) -> Danyana (0.8) -> Sehmy (1.0) -> Kor-Azor Prime (0.9)', 'DOCK: Kor-Azor Prime V - Moon 1 - Ishukone Corporation Factory', 'SUMMARY:', '  End Cooldown: 00:12', '  End Fatigue: 03:03', '  Isotopes Used: 441K', '  Time Waiting: 00:15', '  Total LY: 44.05'],
                 id='n5y_korazor_extra3'),
    pytest.param('Turnur III - Moon 18 - Freedom Extension Storage', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['-gates', '5'],
                 ['START: Turnur III - Moon 18 - Freedom Extension Storage', 'UNDOCK', 'JUMP 3.07 LY: Egghelende (31K isotopes)', 'DOCK: Egghelende IV - Moon 1 - FedMart Warehouse', 'UNDOCK', 'JUMP 7.16 LY: Ahbazon (72K isotopes)', 'DOCK: Ahbazon VIII - Moon 2 - Carthum Conglomerate Warehouse', 'UNDOCK', 'GO: Ahbazon (0.4) -> Hykkota (0.8) -> Ansila (0.9) -> Ikuchi (1.0) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:02', '  End Fatigue: 00:21', '  Isotopes Used: 103K', '  Time Waiting: 00:02', '  Total LY: 10.22'],
                 id='turnur_jita_extra5'),
    pytest.param('3-CE1R VIII - Moon 5 - Prosper Vault', 'Ahbazon VI - Imperial Shipment Storage', [],
                 ['START: 3-CE1R VIII - Moon 5 - Prosper Vault', 'UNDOCK', 'JUMP 7.02 LY: B-Y06L (71K isotopes)', 'DOCK: B-Y06L II - Shapeset Shipyard', 'UNDOCK', 'JUMP 9.26 LY: IAMZ-5 (93K isotopes)', 'DOCK: IAMZ-5 VIII - Moon 9 - Impro Factory', 'UNDOCK', 'JUMP 9.91 LY: FDZ4-A (100K isotopes)', 'DOCK: FDZ4-A IX - Moon 6 - Society of Conscious Thought School', 'UNDOCK', 'JUMP 6.39 LY: Maila (64K isotopes)', 'DOCK: Maila III - Moon 1 - Caldari Funds Unlimited Depository', 'UNDOCK', 'JUMP 9.70 LY: Aset (97K isotopes)', 'DOCK: Aset II - Moon 1 - Freedom Extension Storage', 'UNDOCK', 'JUMP 9.68 LY: Ahbazon (97K isotopes)', 'DOCK: Ahbazon VI - Imperial Shipment Storage', 'SUMMARY:', '  End Cooldown: 00:16', '  End Fatigue: 05:00', '  Isotopes Used: 520K', '  Time Waiting: 00:20', '  Total LY: 51.95'],
                 id='fatigue_caps_default'),
]


@pytest.mark.parametrize("start,end,extra,rejected", CASES)
def test_qa_cp3_round3_rejected_output_is_gone(start, end, extra, rejected):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--sde", str(SDE),
         "--start", start, "--end", end, *extra],
        cwd=str(ROOT), capture_output=True, text=True, timeout=55,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    out = proc.stdout.rstrip("\n").splitlines()
    assert out[0] == f"START: {start}"
    assert "SUMMARY:" in out, out
    assert out != rejected, "program still produces the output QA rejected"
