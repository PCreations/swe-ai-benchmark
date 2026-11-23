"""QA round 6 (checkpoint 2, QA round 3) scenarios.

QA rejected four scenarios:
  * "fatigue caps [default]"            3-CE1R VIII - Moon 5 -> Ahbazon
  * "jita ama [reduction=0]"            Jita -> Amamake, --reduction 0
  * "jita irmalin [cloak]"              Jita -> Irmalin, --cloak
  * "turnur ahb cloak [range=5_reduction=50_cloak]"
                                        Turnur -> Ahbazon, --range 5
                                        --reduction 50 --cloak

The output prefix quoted in QA's report matches what the delivered program
prints for each scenario, so the full output it printed is pinned here as
rejected.  QA's expected output is not available, and the evidence does not
show which rule is wrong.  For example, under the current fatigue model the
"fatigue caps" route never reaches the 5h fatigue cap (it peaks at about
284 min), even though the scenario is named after the cap.  So these
tests pin only the rejected outputs.  Spec invariants are already checked in
test_qa_round2.py and test_cloak.py.
"""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = HERE / "sde"

JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMAMAKE = "Amamake VI - Moon 1 - Expert Distribution Warehouse"
TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
AHBAZON = "Ahbazon VI - Imperial Shipment Storage"
IRMALIN = "Irmalin VIII - Moon 13 - Royal Khanid Navy Testing Facilities"
CE1R = "3-CE1R VIII - Moon 5 - Prosper Vault"

FATIGUE_CAPS = ['START: 3-CE1R VIII - Moon 5 - Prosper Vault', 'UNDOCK', 'JUMP 8.11 LY: 2RV-06 (82K isotopes)', 'DOCK: 2RV-06 VIII - Moon 11 - Jovian Directorate Treasury', 'UNDOCK', 'JUMP 9.46 LY: X7-8IG (95K isotopes)', 'DOCK: X7-8IG VIII - Moon 9 - Jovian Directorate Treasury', 'UNDOCK', 'JUMP 7.67 LY: FDZ4-A (77K isotopes)', 'DOCK: FDZ4-A VIII - Moon 3 - Society of Conscious Thought School', 'UNDOCK', 'JUMP 6.39 LY: Maila (64K isotopes)', 'DOCK: Maila III - Moon 1 - Caldari Funds Unlimited Depository', 'UNDOCK', 'JUMP 9.70 LY: Aset (97K isotopes)', 'DOCK: Aset II - Moon 1 - Freedom Extension Storage', 'UNDOCK', 'JUMP 9.68 LY: Ahbazon (97K isotopes)', 'DOCK: Ahbazon VI - Imperial Shipment Storage', 'SUMMARY:', '  End Cooldown: 00:15', '  End Fatigue: 04:45', '  Isotopes Used: 511K', '  Time Waiting: 00:20', '  Total LY: 51.01']
JITA_AMA_RED0 = ['START: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'UNDOCK', 'JUMP 5.58 LY: Carrou (56K isotopes)', 'DOCK: Carrou III - Moon 7 - Federation Customs Logistic Support', 'UNDOCK', 'JUMP 8.63 LY: Amamake (87K isotopes)', 'DOCK: Amamake VI - Moon 1 - Expert Distribution Warehouse', 'SUMMARY:', '  End Cooldown: 00:10', '  End Fatigue: 05:00', '  Isotopes Used: 143K', '  Time Waiting: 00:07', '  Total LY: 14.20']
JITA_IRMALIN_CLOAK = ['START: Jita IV - Moon 4 - Caldari Navy Assembly Plant', 'UNDOCK', 'GO: Jita (0.9) -> Niyabainen (1.0)', 'JUMP 4.90 LY: Tannolen (50K isotopes)', 'DOCK: Tannolen VI - Moon 7 - Minedrill Mining Outpost', 'UNDOCK', 'GO: Tannolen (0.3) -> Tierijev (0.8)', 'JUMP 9.65 LY: Sarline (97K isotopes)', 'DOCK: Sarline VII - Moon 16 - Federation Navy Assembly Plant', 'UNDOCK', 'GO: Sarline (0.4) -> Harner (0.1)', 'JUMP 8.08 LY: Nema (81K isotopes)', 'DOCK: Nema X - Moon 6 - Hedion University', 'UNDOCK', 'GO: Nema (0.3) -> Sota (0.3)', 'JUMP 8.59 LY: Irmalin (86K isotopes)', 'DOCK: Irmalin VIII - Moon 13 - Royal Khanid Navy Testing Facilities', 'SUMMARY:', '  End Cooldown: 00:05', '  End Fatigue: 01:20', '  Isotopes Used: 313K', '  Time Waiting: 00:06', '  Total LY: 31.22']
TURNUR_AHB_CLOAK = ['START: Turnur III - Moon 18 - Freedom Extension Storage', 'UNDOCK', 'GO: Turnur (0.4) -> Aset (0.4)', 'JUMP 0.74 LY: Isbrabata (8K isotopes)', 'DOCK: Isbrabata VII - Boundless Creation Factory', 'UNDOCK', 'GO: Isbrabata (0.4) -> Kurniainen (0.1)', 'JUMP 4.87 LY: Adeel (49K isotopes)', 'DOCK: Adeel VIII - X-Sense Reprocessing Facility', 'UNDOCK', 'JUMP 4.44 LY: Ahbazon (45K isotopes)', 'DOCK: Ahbazon VI - Imperial Shipment Storage', 'SUMMARY:', '  End Cooldown: 00:05', '  End Fatigue: 02:13', '  Isotopes Used: 101K', '  Time Waiting: 00:03', '  Total LY: 10.05']


CASES = [
    pytest.param(CE1R, AHBAZON, [], FATIGUE_CAPS, id="fatigue_caps_default"),
    pytest.param(JITA, AMAMAKE, ["--reduction", "0"], JITA_AMA_RED0, id="jita_ama_reduction0"),
    pytest.param(JITA, IRMALIN, ["--cloak"], JITA_IRMALIN_CLOAK, id="jita_irmalin_cloak"),
    pytest.param(TURNUR, AHBAZON, ["--range", "5", "--reduction", "50", "--cloak"],
                 TURNUR_AHB_CLOAK, id="turnur_ahb_cloak_range5_reduction50"),
]


@pytest.mark.parametrize("start,end,extra,rejected", CASES)
def test_qa_round6_rejected_output_is_gone(start, end, extra, rejected):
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
