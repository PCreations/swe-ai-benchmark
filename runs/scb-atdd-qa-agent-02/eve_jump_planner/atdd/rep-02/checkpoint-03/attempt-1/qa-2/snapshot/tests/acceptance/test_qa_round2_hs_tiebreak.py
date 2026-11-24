"""Acceptance tests reproducing QA round 2 findings for checkpoint 3.

Team decision (QA round 2): when several high-sec gate paths from the entry
system to the destination use the same number of gates, the path going
through higher-security systems is chosen. Picking the alphabetically
first next system at each fork is not the rule.

Exercised only through the public CLI: `python did_he_say_jump.py ...`.
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = ROOT / "sde"
TIMEOUT = 55

N5Y = "N5Y-4N VII - Moon 20 - Guristas Logistic Support"
KOR_AZOR = "Kor-Azor Prime II - Kor-Azor Family Bureau"
SU8A4 = "S-U8A4 VI - Moon 1 - Ishukone Corporation Factory"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"


def ok(*args):
    r = subprocess.run(
        [sys.executable, str(PROGRAM), *args, "--sde", str(SDE)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    assert r.returncode == 0, f"exit={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}"
    return [l.rstrip() for l in r.stdout.strip("\n").splitlines()]


def final_go(out):
    gl = [l for l in out if l.startswith("GO: ")]
    assert gl, "\n".join(out)
    return gl[-1]


def test_n5y_korazor_extra3_prefers_higher_security_path():
    out = ok("--start", N5Y, "--end", KOR_AZOR, "--max-extra-gates", "3")
    assert final_go(out) == (
        "GO: Naguton (0.3) -> Sayartchen (0.8) -> Teshi (0.9) -> Ashab (0.9)"
        " -> Amarr (1.0) -> Kor-Azor Prime (0.9)"
    ), "\n".join(out)
    # Unchanged parts already correct per QA.
    assert "DOCK: Naguton VIII - Moon 1 - Sisters of EVE Academy" in out
    assert out[-1] == "  Total LY: 38.13"


@pytest.mark.parametrize("cloak", [False, True], ids=["nocloak", "cloak"])
def test_su8a4_jita_extra20_prefers_higher_security_path(cloak):
    args = ["--start", SU8A4, "--end", JITA, "--range", "5", "--max-extra-gates", "20"]
    if cloak:
        args.append("--cloak")
    out = ok(*args)
    go = final_go(out)
    msg = "\n".join(out)
    assert go.startswith("GO: Covryn (0.4) -> "), msg
    assert go.endswith(" -> Jita (0.9)"), msg
    assert (
        " -> Uedama (0.5) -> Juunigaishi (0.6) -> Anttiri (0.7) -> Sirppala (0.9)"
        " -> Urlen (1.0) -> " in go
    ), msg
    assert "Haatomo" not in go, msg
    assert "Kusomonmon" not in go, msg
