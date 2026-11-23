"""QA round 2 regression scenarios.

QA rejected the program's output for two scenarios:
  * "fatigue caps [default]"  (3-CE1R ... -> Ahbazon, default options)
  * "jita ama [reduction=0]"  (Jita -> Amamake, --reduction 0)

QA's expected output is not available, only the fact that the output produced
by the delivered program is wrong.  These tests therefore pin the exact output
QA rejected (it must no longer be produced) and additionally check the
spec-level invariants that any correct answer must satisfy (format, minimum
jump count, jump range, fatigue <= 5h, cooldown <= 30min).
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

REJECTED_FATIGUE_CAPS = [
    'START: 3-CE1R VIII - Moon 5 - Prosper Vault',
    'UNDOCK',
    'JUMP 8.11 LY: 2RV-06 (82K isotopes)',
    'DOCK: 2RV-06 VIII - Moon 11 - Jovian Directorate Treasury',
    'UNDOCK',
    'JUMP 9.46 LY: X7-8IG (95K isotopes)',
    'DOCK: X7-8IG VIII - Moon 9 - Jovian Directorate Treasury',
    'UNDOCK',
    'JUMP 7.67 LY: FDZ4-A (77K isotopes)',
    'DOCK: FDZ4-A IX - Moon 6 - Society of Conscious Thought School',
    'UNDOCK',
    'JUMP 6.39 LY: Maila (64K isotopes)',
    'DOCK: Maila III - Moon 1 - Caldari Funds Unlimited Depository',
    'UNDOCK',
    'JUMP 9.70 LY: Aset (97K isotopes)',
    'DOCK: Aset II - Moon 1 - Freedom Extension Storage',
    'UNDOCK',
    'JUMP 9.68 LY: Ahbazon (97K isotopes)',
    'DOCK: Ahbazon VI - Imperial Shipment Storage',
    'SUMMARY:',
    '  End Cooldown: 00:15',
    '  End Fatigue: 04:45',
    '  Isotopes Used: 511K',
    '  Time Waiting: 00:20',
    '  Total LY: 51.01',
]

REJECTED_JITA_AMA_RED0 = [
    'START: Jita IV - Moon 4 - Caldari Navy Assembly Plant',
    'UNDOCK',
    'JUMP 5.58 LY: Carrou (56K isotopes)',
    'DOCK: Carrou III - Moon 7 - Federation Customs Logistic Support',
    'UNDOCK',
    'JUMP 8.63 LY: Amamake (87K isotopes)',
    'DOCK: Amamake VI - Moon 1 - Expert Distribution Warehouse',
    'SUMMARY:',
    '  End Cooldown: 00:06',
    '  End Fatigue: 05:00',
    '  Isotopes Used: 143K',
    '  Time Waiting: 00:07',
    '  Total LY: 14.20',
]

CASES = [
    pytest.param('3-CE1R VIII - Moon 5 - Prosper Vault',
                 'Ahbazon VI - Imperial Shipment Storage', [], 6, 10,
                 REJECTED_FATIGUE_CAPS, id='fatigue_caps_default'),
    pytest.param('Jita IV - Moon 4 - Caldari Navy Assembly Plant',
                 'Amamake VI - Moon 1 - Expert Distribution Warehouse',
                 ['--reduction', '0'], 2, 10,
                 REJECTED_JITA_AMA_RED0, id='jita_ama_reduction0'),
]

JUMP_RE = re.compile(r"^JUMP (\d+\.\d\d) LY: (.+) \((\d{1,3}(?:,\d{3})*)K isotopes\)$")
TIME_RE = re.compile(r"^(\d{2,}):([0-5]\d)$")


def _minutes(value):
    m = TIME_RE.match(value)
    assert m, value
    return int(m.group(1)) * 60 + int(m.group(2))


@pytest.mark.parametrize("start,end,extra,jumps,rng,rejected", CASES)
def test_qa_round2_scenario(start, end, extra, jumps, rng, rejected):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--sde", str(SDE), "--start", start, "--end", end, *extra],
        cwd=str(ROOT), capture_output=True, text=True, timeout=55,
    )
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout.rstrip("\n").splitlines()

    # Spec invariants every correct plan must satisfy.
    assert out[0] == f"START: {start}"
    s = out.index("SUMMARY:")
    body, summary = out[1:s], out[s + 1:]
    assert len(body) == 3 * jumps, body  # minimum number of jumps
    total = 0.0
    for i in range(0, len(body), 3):
        assert body[i] == "UNDOCK"
        m = JUMP_RE.match(body[i + 1])
        assert m, body[i + 1]
        assert float(m.group(1)) <= rng
        total += float(m.group(1))
        assert body[i + 2].startswith("DOCK: ")
    assert body[-1] == f"DOCK: {end}"
    keys = [l.split(":", 1)[0] for l in summary]
    assert keys == ["  End Cooldown", "  End Fatigue", "  Isotopes Used",
                    "  Time Waiting", "  Total LY"]
    vals = {l.split(":", 1)[0].strip(): l.split(":", 1)[1].strip() for l in summary}
    assert _minutes(vals["End Cooldown"]) <= 30
    assert _minutes(vals["End Fatigue"]) <= 300
    assert abs(float(vals["Total LY"]) - total) < 0.005 * jumps + 0.011

    # QA rejected exactly this output for this scenario.
    assert out != rejected, "program still produces the output QA rejected"
