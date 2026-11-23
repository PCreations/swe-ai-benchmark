"""QA round 2 for checkpoint 3 (high-sec destinations, --max-extra-gates).

QA rejected 12 scenarios.  QA's report only shows a truncated prefix of the
output.  For each scenario below, that prefix is exactly what the delivered
program prints, so the report quotes our rejected output.  QA's expected
output is not available, so these tests pin the full rejected output and
require the program to print something different.

Scenarios whose rejected output changed after the round-1 fix (pinned here):
  * "cloak advantage [extra=20_range=5_cloak=False]"  -gates 20 --range 5
  * "cloak advantage [extra=3]"                       -gates 3
  * "n5y korazor [extra=0]"   (new)                   -gates 0
  * "n5y korazor [extra=3]"                           -gates 3
  * "turnur jita [extra=5]"                           -gates 5
  * "cloak advantage [extra=3_range=5_cloak=True]": QA's prefix
    ("JUMP 2.64 LY: 35-RK9 ... UNDOCK / GO: 35-RK9 (") is not what we print
    for -gates 3 --range 5 --cloak; that output starts with
    "GO: S-U8A4 -> 6-U2M8 / JUMP 4.31 LY: Barleguet", which is the prefix QA
    quotes for "[extra=3_cloak]" (same as in round 1).  We print the 35-RK9
    prefix for --range 5 --cloak with -gates 20 (the cloak counterpart of
    the "extra=20_range=5_cloak=False" scenario).  That output is pinned
    here as rejected.

Scenarios whose rejected output is unchanged since round 1 are still covered
by test_qa_cp3_round1.py, and those tests still fail: "chard adacene
[extra=5]", "cloak advantage [extra=3_cloak]" (both readings),
"fatigue caps [default]", "jita irmalin [cloak]", "orvolle hako [cloak]" and
"turnur ahb cloak [range=5_reduction=50_cloak]".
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
                 ['START: S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'UNDOCK', 'JUMP 1.47 LY: DP34-U (15K isotopes)', 'DOCK: DP34-U V - Moon 1 - Intaki Commerce Trading Post', 'UNDOCK', 'JUMP 4.96 LY: Covryn (50K isotopes)', 'DOCK: Covryn III - Federal Defense Union Logistic Support', 'UNDOCK', 'JUMP 4.96 LY: Lisbaetanne (50K isotopes)', 'DOCK: Lisbaetanne I - CBD Corporation Storage', 'UNDOCK', 'GO: Lisbaetanne (0.4) -> Aere (0.6) -> Arnon (0.8) -> Emsar (0.7) -> Manarq (0.8) -> Tar (0.8) -> Pakhshi (0.8) -> Synchelle (0.9) -> Kassigainen (0.9) -> Hatakani (0.9) -> Sivala (0.6) -> Uedama (0.5) -> Haatomo (0.6) -> Suroken (0.7) -> Kusomonmon (0.8) -> Urlen (1.0) -> Perimeter (1.0) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:02', '  End Fatigue: 00:22', '  Isotopes Used: 114K', '  Time Waiting: 00:03', '  Total LY: 11.40'],
                 id='cloak_advantage_extra20_range5_nocloak'),
    pytest.param('S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['--max-extra-gates', '3'],
                 ['START: S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'UNDOCK', 'JUMP 5.01 LY: Barleguet (51K isotopes)', 'DOCK: Barleguet IV - Moon 2 - CONCORD Bureau', 'UNDOCK', 'JUMP 9.69 LY: Aubenall (97K isotopes)', 'DOCK: Aubenall II - Paragon Fulfillment Center', 'UNDOCK', 'JUMP 9.00 LY: Passari (90K isotopes)', 'DOCK: Passari VIII - Joint Harvesting Food Packaging', 'UNDOCK', 'GO: Passari (0.4) -> Litiura (0.5) -> Uemisaisen (0.6) -> Isanamo (0.6) -> Sobaseki (0.8) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:03', '  End Fatigue: 00:48', '  Isotopes Used: 237K', '  Time Waiting: 00:03', '  Total LY: 23.69'],
                 id='cloak_advantage_extra3'),
    pytest.param('S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['--max-extra-gates', '20', '--range', '5', '--cloak'],
                 ['START: S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'UNDOCK', 'JUMP 2.64 LY: 35-RK9 (27K isotopes)', 'DOCK: 35-RK9 IX - Moon 4 - Intaki Syndicate Bureau', 'UNDOCK', 'GO: 35-RK9 (-0.2) -> IIRH-G (-0.3)', 'JUMP 4.79 LY: Ladistier (48K isotopes)', 'DOCK: Ladistier VI - Moon 4 - President Bureau', 'UNDOCK', 'GO: Ladistier (0.3) -> Old Man Star (0.3)', 'JUMP 2.35 LY: Deven (24K isotopes)', 'DOCK: Deven V - Moon 16 - Ducia Foundry Mining Outpost', 'UNDOCK', 'GO: Deven (0.3) -> Nagamanen (0.3)', 'JUMP 3.94 LY: Asakai (40K isotopes)', 'DOCK: Asakai II - State Protectorate Testing Facilities', 'UNDOCK', 'GO: Asakai (0.3) -> Vaaralen (0.3)', 'JUMP 4.46 LY: Hakonen (45K isotopes)', 'DOCK: Hakonen VII - Paragon Fulfillment Center', 'UNDOCK', 'GO: Hakonen (0.3) -> Obe (0.3)', 'JUMP 0.33 LY: Ohkunen (4K isotopes)', 'DOCK: Ohkunen VI - Joint Harvesting Mining Outpost', 'UNDOCK', 'GO: Ohkunen (0.4) -> Mastakomon (0.5) -> Uchoshi (0.5) -> Vouskiaho (0.5) -> Vasala (0.5) -> Kiainti (0.5) -> Hentogaira (0.6) -> Akkilen (0.7) -> Vattuolen (0.7) -> Uoyonen (0.7) -> Gekutami (0.7) -> Jakanerva (0.7) -> Saisio (0.7) -> Nomaa (0.6) -> Poinen (0.6) -> Josameto (0.6) -> New Caldari (1.0) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:04', '  End Fatigue: 00:33', '  Isotopes Used: 186K', '  Time Waiting: 00:09', '  Total LY: 18.50'],
                 id='cloak_advantage_extra20_range5_cloak'),
    pytest.param('N5Y-4N VII - Moon 20 - Guristas Logistic Support', 'Kor-Azor Prime V - Moon 1 - Ishukone Corporation Factory', ['--max-extra-gates', '0'],
                 ['START: N5Y-4N VII - Moon 20 - Guristas Logistic Support', 'UNDOCK', 'JUMP 2.01 LY: K3JR-J (21K isotopes)', 'DOCK: K3JR-J VIII - Guristas Assembly Plant', 'UNDOCK', 'JUMP 9.71 LY: 5ZXX-K (98K isotopes)', "DOCK: 5ZXX-K V - Moon 17 - Mordu's Legion Testing Facilities", 'UNDOCK', 'JUMP 8.07 LY: Pavanakka (81K isotopes)', 'DOCK: Pavanakka III - Caldari Constructions Warehouse', 'UNDOCK', 'JUMP 8.98 LY: Amasiree (90K isotopes)', 'DOCK: Amasiree VI - Moon 6 - Bank of Luminaire Depository', 'UNDOCK', 'JUMP 9.86 LY: Ziasad (99K isotopes)', 'DOCK: Ziasad IX - Moon 3 - Genolution Biotech Production', 'UNDOCK', 'JUMP 7.45 LY: Ami (75K isotopes)', 'DOCK: Ami XI - Moon 1 - Emperor Family Bureau', 'UNDOCK', 'GO: Ami (0.4) -> Amdonen (0.6) -> Kor-Azor Prime (0.9)', 'DOCK: Kor-Azor Prime V - Moon 1 - Ishukone Corporation Factory', 'SUMMARY:', '  End Cooldown: 00:12', '  End Fatigue: 03:25', '  Isotopes Used: 461K', '  Time Waiting: 00:14', '  Total LY: 46.09'],
                 id='n5y_korazor_extra0'),
    pytest.param('N5Y-4N VII - Moon 20 - Guristas Logistic Support', 'Kor-Azor Prime V - Moon 1 - Ishukone Corporation Factory', ['--max-extra-gates', '3'],
                 ['START: N5Y-4N VII - Moon 20 - Guristas Logistic Support', 'UNDOCK', 'JUMP 2.01 LY: K3JR-J (21K isotopes)', 'DOCK: K3JR-J VIII - Guristas Assembly Plant', 'UNDOCK', 'JUMP 9.71 LY: 5ZXX-K (98K isotopes)', "DOCK: 5ZXX-K V - Moon 17 - Mordu's Legion Testing Facilities", 'UNDOCK', 'JUMP 6.03 LY: Aunenen (61K isotopes)', 'DOCK: Aunenen II - Echelon Entertainment Development Studio', 'UNDOCK', 'JUMP 9.17 LY: Hysera (92K isotopes)', 'DOCK: Hysera II - Corporate Police Force Assembly Plant', 'UNDOCK', 'JUMP 9.93 LY: Goinard (100K isotopes)', 'DOCK: Goinard III - Moon 2 - CONCORD Bureau', 'UNDOCK', 'JUMP 9.39 LY: Zatamaka (94K isotopes)', 'DOCK: Zatamaka X - Moon 2 - CONCORD Bureau', 'UNDOCK', 'GO: Zatamaka (0.4) -> Shokal (0.5) -> Nibainkier (0.7) -> Danyana (0.8) -> Sehmy (1.0) -> Kor-Azor Prime (0.9)', 'DOCK: Kor-Azor Prime V - Moon 1 - Ishukone Corporation Factory', 'SUMMARY:', '  End Cooldown: 00:11', '  End Fatigue: 03:23', '  Isotopes Used: 463K', '  Time Waiting: 00:13', '  Total LY: 46.24'],
                 id='n5y_korazor_extra3'),
    pytest.param('Turnur III - Moon 18 - Freedom Extension Storage', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['-gates', '5'],
                 ['START: Turnur III - Moon 18 - Freedom Extension Storage', 'UNDOCK', 'JUMP 8.64 LY: Kubinen (87K isotopes)', 'DOCK: Kubinen VI - Moon 2 - Lai Dai Corporation Factory', 'UNDOCK', 'JUMP 8.04 LY: Passari (81K isotopes)', 'DOCK: Passari VIII - Joint Harvesting Food Packaging', 'UNDOCK', 'GO: Passari (0.4) -> Litiura (0.5) -> Uemisaisen (0.6) -> Isanamo (0.6) -> Sobaseki (0.8) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:02', '  End Fatigue: 00:31', '  Isotopes Used: 167K', '  Time Waiting: 00:02', '  Total LY: 16.67'],
                 id='turnur_jita_extra5'),
]


@pytest.mark.parametrize("start,end,extra,rejected", CASES)
def test_qa_cp3_round2_rejected_output_is_gone(start, end, extra, rejected):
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
