"""QA round 1 for checkpoint 3 (high-sec destinations, --max-extra-gates).

QA rejected 11 scenarios: seven new high-sec ones and four regressions
from earlier checkpoints:
  * "chard adacene [extra=5]"      Chardalane I -> Adacyne, -gates 5
  * "cloak advantage [...]"        S-U8A4 VI - Moon 1 -> Jita IV - Moon 4
                                   (extra=20 range=5; extra=3; extra=3 cloak;
                                   extra=3 range=5 cloak)
  * "n5y korazor [extra=3]"        N5Y-4N -> Kor-Azor Prime, -gates 3
  * "turnur jita [extra=5]"        Turnur -> Jita, -gates 5
  * "fatigue caps [default]"       3-CE1R -> Ahbazon
  * "jita irmalin [cloak]"         Jita -> Irmalin, --cloak
  * "orvolle hako [cloak]"         Orvolle I -> Hakonen, --cloak
  * "turnur ahb cloak [range=5_reduction=50_cloak]"

QA's report shows only a truncated prefix of each output. For nine
scenarios, that prefix is exactly what the delivered program prints with the
literal parameters, so the report quotes our rejected output. QA's expected
output is not available, so these tests pin the full rejected output and
require the program to print something different.

The two "cloak advantage" scenarios that combine extra=3 with cloak differ.
Our output for "-gates 3 --range 5 --cloak" starts with
"GO: S-U8A4 -> 6-U2M8, JUMP 4.31 LY: Barleguet", which is the prefix QA
quotes for "[extra=3_cloak]". QA's prefix for "[extra=3_range=5_cloak=True]"
("JUMP 3.53 LY: Y9G-KS ... GO: Y9G-KS") is not what we print for those
parameters. Either reading means our outputs for these parameter sets are
wrong, so these two cases also pin the current outputs (literal parameters)
as rejected.

End stations: the scenario names give only the system ("adacene" =
Adacyne, "korazor" = Kor-Azor Prime, "hako" = Hakonen). The route up to the
last dock does not depend on which station in that system is the end, and
QA's prefixes match the routes below.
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
    pytest.param('Chardalane I - Combined Harvest Plantation', 'Adacyne V - Moon 8 - The Scope Development Studio', ['--max-extra-gates', '5'],
                 ['START: Chardalane I - Combined Harvest Plantation', 'UNDOCK', 'JUMP 3.66 LY: Oulley (37K isotopes)', 'DOCK: Oulley IV - Federation Navy Assembly Plant', 'UNDOCK', 'JUMP 8.59 LY: Yvangier (86K isotopes)', 'DOCK: Yvangier VIII - X-Sense Chemical Storage', 'UNDOCK', 'GO: Yvangier (0.4) -> Charmerout (0.6) -> Caslemon (0.6) -> Mesybier (0.5) -> Orvolle (0.7) -> Osmeden (0.7) -> Adacyne (0.5)', 'DOCK: Adacyne V - Moon 8 - The Scope Development Studio', 'SUMMARY:', '  End Cooldown: 00:02', '  End Fatigue: 00:23', '  Isotopes Used: 123K', '  Time Waiting: 00:02', '  Total LY: 12.26'],
                 id='chard_adacene_extra5'),
    pytest.param('S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['--max-extra-gates', '20', '--range', '5'],
                 ['START: S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'UNDOCK', 'JUMP 2.64 LY: 35-RK9 (27K isotopes)', 'DOCK: 35-RK9 IX - Moon 4 - Intaki Syndicate Bureau', 'UNDOCK', 'JUMP 3.25 LY: Covryn (33K isotopes)', 'DOCK: Covryn III - Federal Defense Union Logistic Support', 'UNDOCK', 'JUMP 4.96 LY: Lisbaetanne (50K isotopes)', 'DOCK: Lisbaetanne I - CBD Corporation Storage', 'UNDOCK', 'GO: Lisbaetanne (0.4) -> Aere (0.6) -> Arnon (0.8) -> Emsar (0.7) -> Manarq (0.8) -> Tar (0.8) -> Pakhshi (0.8) -> Synchelle (0.9) -> Kassigainen (0.9) -> Hatakani (0.9) -> Sivala (0.6) -> Uedama (0.5) -> Haatomo (0.6) -> Suroken (0.7) -> Kusomonmon (0.8) -> Urlen (1.0) -> Perimeter (1.0) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:02', '  End Fatigue: 00:21', '  Isotopes Used: 109K', '  Time Waiting: 00:03', '  Total LY: 10.85'],
                 id='cloak_advantage_extra20_range5_nocloak'),
    pytest.param('S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['--max-extra-gates', '3'],
                 ['START: S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'UNDOCK', 'JUMP 6.24 LY: T-LIWS (63K isotopes)', 'DOCK: T-LIWS II - Caldari Navy Anchorage', 'UNDOCK', 'JUMP 9.10 LY: Rakapas (91K isotopes)', 'DOCK: Rakapas II - State Protectorate Logistic Support', 'UNDOCK', 'JUMP 6.96 LY: Passari (70K isotopes)', 'DOCK: Passari VIII - Joint Harvesting Food Packaging', 'UNDOCK', 'GO: Passari (0.4) -> Litiura (0.5) -> Uemisaisen (0.6) -> Isanamo (0.6) -> Sobaseki (0.8) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:03', '  End Fatigue: 00:45', '  Isotopes Used: 223K', '  Time Waiting: 00:04', '  Total LY: 22.30'],
                 id='cloak_advantage_extra3'),
    pytest.param('S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['--max-extra-gates', '3', '--cloak'],
                 ['START: S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'UNDOCK', 'GO: S-U8A4 (-0.4) -> 6-U2M8 (-0.3)', 'JUMP 9.69 LY: Vey (97K isotopes)', 'DOCK: Vey VI - Moon 10 - Astral Mining Inc. Mineral Reserve', 'UNDOCK', 'GO: Vey (0.2) -> Frarie (0.4)', 'JUMP 7.99 LY: Passari (80K isotopes)', 'DOCK: Passari VIII - Joint Harvesting Food Packaging', 'UNDOCK', 'GO: Passari (0.4) -> Litiura (0.5) -> Uemisaisen (0.6) -> Isanamo (0.6) -> Sobaseki (0.8) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:02', '  End Fatigue: 00:32', '  Isotopes Used: 177K', '  Time Waiting: 00:02', '  Total LY: 17.67'],
                 id='cloak_advantage_extra3_cloak'),
    pytest.param('S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['-gates', '3', '--range', '5', '--cloak'],
                 ['START: S-U8A4 VI - Moon 1 - Ishukone Corporation Factory', 'UNDOCK', 'GO: S-U8A4 (-0.4) -> 6-U2M8 (-0.3)', 'JUMP 4.31 LY: Barleguet (44K isotopes)', 'DOCK: Barleguet IV - Moon 2 - CONCORD Bureau', 'UNDOCK', 'GO: Barleguet (0.1) -> Aulbres (0.1)', 'JUMP 4.52 LY: Vey (46K isotopes)', 'DOCK: Vey VI - Moon 10 - Astral Mining Inc. Mineral Reserve', 'UNDOCK', 'GO: Vey (0.2) -> Frarie (0.4)', 'JUMP 4.98 LY: Kinakka (50K isotopes)', 'DOCK: Kinakka III - Lai Dai Corporation Factory', 'UNDOCK', 'JUMP 4.98 LY: Passari (50K isotopes)', 'DOCK: Passari VIII - Joint Harvesting Food Packaging', 'UNDOCK', 'GO: Passari (0.4) -> Litiura (0.5) -> Uemisaisen (0.6) -> Isanamo (0.6) -> Sobaseki (0.8) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:03', '  End Fatigue: 00:37', '  Isotopes Used: 188K', '  Time Waiting: 00:05', '  Total LY: 18.79'],
                 id='cloak_advantage_extra3_range5_cloak'),
    pytest.param('N5Y-4N VII - Moon 20 - Guristas Logistic Support', 'Kor-Azor Prime V - Moon 1 - Ishukone Corporation Factory', ['--max-extra-gates', '3'],
                 ['START: N5Y-4N VII - Moon 20 - Guristas Logistic Support', 'UNDOCK', 'JUMP 2.01 LY: K3JR-J (21K isotopes)', 'DOCK: K3JR-J VIII - Guristas Assembly Plant', 'UNDOCK', 'JUMP 9.71 LY: 5ZXX-K (98K isotopes)', "DOCK: 5ZXX-K V - Moon 17 - Mordu's Legion Testing Facilities", 'UNDOCK', 'JUMP 8.62 LY: Eha (87K isotopes)', 'DOCK: Eha III - State Protectorate Logistic Support', 'UNDOCK', 'JUMP 9.03 LY: Ruerrotta (91K isotopes)', 'DOCK: Ruerrotta II - Combined Harvest Plantation', 'UNDOCK', 'JUMP 8.38 LY: Toon (84K isotopes)', 'DOCK: Toon VIII - Moon 2 - Genolution Biotech Research Center', 'UNDOCK', 'JUMP 6.31 LY: Zatamaka (64K isotopes)', 'DOCK: Zatamaka X - Moon 2 - CONCORD Bureau', 'UNDOCK', 'GO: Zatamaka (0.4) -> Shokal (0.5) -> Nibainkier (0.7) -> Danyana (0.8) -> Sehmy (1.0) -> Kor-Azor Prime (0.9)', 'DOCK: Kor-Azor Prime V - Moon 1 - Ishukone Corporation Factory', 'SUMMARY:', '  End Cooldown: 00:12', '  End Fatigue: 03:03', '  Isotopes Used: 441K', '  Time Waiting: 00:15', '  Total LY: 44.05'],
                 id='n5y_korazor_extra3'),
    pytest.param('Turnur III - Moon 18 - Freedom Extension Storage', 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', ['-gates', '5'],
                 ['START: Turnur III - Moon 18 - Freedom Extension Storage', 'UNDOCK', 'JUMP 9.06 LY: Enderailen (91K isotopes)', 'DOCK: Enderailen IV - Zainou Biotech Production', 'UNDOCK', 'JUMP 7.43 LY: Passari (75K isotopes)', 'DOCK: Passari VIII - Joint Harvesting Food Packaging', 'UNDOCK', 'GO: Passari (0.4) -> Litiura (0.5) -> Uemisaisen (0.6) -> Isanamo (0.6) -> Sobaseki (0.8) -> Jita (0.9)', 'DOCK: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:02', '  End Fatigue: 00:30', '  Isotopes Used: 165K', '  Time Waiting: 00:02', '  Total LY: 16.48'],
                 id='turnur_jita_extra5'),
    pytest.param('3-CE1R VIII - Moon 5 - Prosper Vault', 'Ahbazon VI - Imperial Shipment Storage', [],
                 ['START: 3-CE1R VIII - Moon 5 - Prosper Vault', 'UNDOCK', 'JUMP 7.02 LY: B-Y06L (71K isotopes)', 'DOCK: B-Y06L II - Shapeset Shipyard', 'UNDOCK', 'JUMP 9.26 LY: IAMZ-5 (93K isotopes)', 'DOCK: IAMZ-5 VIII - Moon 9 - Impro Factory', 'UNDOCK', 'JUMP 9.91 LY: FDZ4-A (100K isotopes)', 'DOCK: FDZ4-A VIII - Moon 3 - Society of Conscious Thought School', 'UNDOCK', 'JUMP 6.39 LY: Maila (64K isotopes)', 'DOCK: Maila III - Moon 1 - Caldari Funds Unlimited Depository', 'UNDOCK', 'JUMP 9.70 LY: Aset (97K isotopes)', 'DOCK: Aset II - Moon 1 - Freedom Extension Storage', 'UNDOCK', 'JUMP 9.68 LY: Ahbazon (97K isotopes)', 'DOCK: Ahbazon VI - Imperial Shipment Storage', 'SUMMARY:', '  End Cooldown: 00:16', '  End Fatigue: 05:00', '  Isotopes Used: 520K', '  Time Waiting: 00:20', '  Total LY: 51.95'],
                 id='fatigue_caps_default'),
    pytest.param('Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'Irmalin VIII - Moon 13 - Royal Khanid Navy Testing Facilities', ['--cloak'],
                 ['START: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'UNDOCK', 'JUMP 6.46 LY: Tannolen (65K isotopes)', 'DOCK: Tannolen VI - Moon 7 - Minedrill Mining Outpost', 'UNDOCK', 'GO: Tannolen (0.3) -> Tierijev (0.8)', 'JUMP 9.65 LY: Sarline (97K isotopes)', 'DOCK: Sarline VII - Moon 16 - Federation Navy Assembly Plant', 'UNDOCK', 'JUMP 8.39 LY: Sadana (84K isotopes)', 'DOCK: Sadana I - Ministry of War Information Center', 'UNDOCK', 'GO: Sadana (0.4) -> Onanam (0.4)', 'JUMP 9.05 LY: Irmalin (91K isotopes)', 'DOCK: Irmalin VIII - Moon 13 - Royal Khanid Navy Testing Facilities', 'SUMMARY:', '  End Cooldown: 00:05', '  End Fatigue: 01:32', '  Isotopes Used: 336K', '  Time Waiting: 00:06', '  Total LY: 33.56'],
                 id='jita_irmalin_cloak'),
    pytest.param('Orvolle I - Federation Navy Assembly Plant', 'Hakonen IX - Moon 9 - Caldari Navy Assembly Plant', ['--cloak'],
                 ['START: Orvolle I - Federation Navy Assembly Plant', 'UNDOCK', 'GO: Orvolle (0.7) -> Mesybier (0.5)', 'JUMP 5.61 LY: Oto (57K isotopes)', 'DOCK: Oto VIII - Moon 4 - Minedrill Mining Outpost', 'UNDOCK', 'JUMP 8.16 LY: Hakonen (82K isotopes)', 'DOCK: Hakonen IX - Moon 9 - Caldari Navy Assembly Plant', 'SUMMARY:', '  End Cooldown: 00:02', '  End Fatigue: 00:26', '  Isotopes Used: 138K', '  Time Waiting: 00:02', '  Total LY: 13.77'],
                 id='orvolle_hako_cloak'),
    pytest.param('Turnur III - Moon 18 - Freedom Extension Storage', 'Ahbazon VI - Imperial Shipment Storage', ['--range', '5', '--reduction', '50', '--cloak'],
                 ['START: Turnur III - Moon 18 - Freedom Extension Storage', 'UNDOCK', 'JUMP 0.95 LY: Isbrabata (10K isotopes)', 'DOCK: Isbrabata VII - Boundless Creation Factory', 'UNDOCK', 'GO: Isbrabata (0.4) -> Kurniainen (0.1)', 'JUMP 4.87 LY: Adeel (49K isotopes)', 'DOCK: Adeel VIII - X-Sense Reprocessing Facility', 'UNDOCK', 'JUMP 4.44 LY: Ahbazon (45K isotopes)', 'DOCK: Ahbazon VI - Imperial Shipment Storage', 'SUMMARY:', '  End Cooldown: 00:05', '  End Fatigue: 02:23', '  Isotopes Used: 103K', '  Time Waiting: 00:03', '  Total LY: 10.26'],
                 id='turnur_ahb_cloak_range5_reduction50'),
]


# "n5y korazor [extra=3]": the spec ranks "Distance to entrance gate" first.
# Within the 2 + 3 HS-gate budget the unique closest station is Zatamaka X -
# Moon 2 (0.001 AU from the Shokal gate; Naguton 7.8 AU, Ami 18.5 AU), and its
# HS path is unique.  This pin (Zatamaka, LY-first) together with the round-2
# pin (Zatamaka, waiting-first) would forbid every spec-conforming answer, so
# this case now checks the entry the spec requires instead of the pin.
#
# REVERTED in checkpoint 3, QA round 3: QA rejected this exact pinned output
# again in round 3 ("n5y korazor [extra=3]"), so the Zatamaka-required
# override contradicts QA's expected output. The original
# "rejected output is gone" check applies again (also in test_qa_cp3_round3.py).
SPEC_REQUIRED = {}


@pytest.mark.parametrize("start,end,extra,rejected", CASES)
def test_qa_cp3_round1_rejected_output_is_gone(start, end, extra, rejected):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--sde", str(SDE),
         "--start", start, "--end", end, *extra],
        cwd=str(ROOT), capture_output=True, text=True, timeout=55,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    out = proc.stdout.rstrip("\n").splitlines()
    assert out[0] == f"START: {start}"
    assert "SUMMARY:" in out, out
    if (start, tuple(extra)) in SPEC_REQUIRED:
        # CORRECTED in checkpoint 3, QA round 2 (see SPEC_REQUIRED).
        for line in SPEC_REQUIRED[(start, tuple(extra))]:
            assert line in out, (line, out)
        return
    assert out != rejected, "program still produces the output QA rejected"
