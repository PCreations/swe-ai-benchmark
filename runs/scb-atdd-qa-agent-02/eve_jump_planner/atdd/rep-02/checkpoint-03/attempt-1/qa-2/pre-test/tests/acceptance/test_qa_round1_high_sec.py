"""Acceptance tests reproducing QA round 1 findings for checkpoint 3 (HS destinations).

Team decision (QA round 1): among HS entry candidates within the
``--max-extra-gates`` budget, the plan with the fewest jump-drive jumps wins;
the station->entrance-gate warp distance only decides between entries that
need the same number of jumps.

Exercised only through the public CLI: `python did_he_say_jump.py ...`.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "did_he_say_jump.py"
SDE = ROOT / "sde"
TIMEOUT = 55

TURNUR = "Turnur III - Moon 18 - Freedom Extension Storage"
JITA = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
CHARDALANE = "Chardalane I - Combined Harvest Plantation"
OSMEDEN = "Osmeden III - Federal Administration Information Center"
N5Y = "N5Y-4N VII - Moon 20 - Guristas Logistic Support"
KOR_AZOR = "Kor-Azor Prime II - Kor-Azor Family Bureau"
SU8A4 = "S-U8A4 VI - Moon 1 - Ishukone Corporation Factory"

JUMP_RE = re.compile(r"JUMP (\d+\.\d\d) LY: (.+) \(\d+K isotopes\)")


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


def jumps(out):
    res = []
    for l in out:
        if l.startswith("JUMP "):
            m = JUMP_RE.fullmatch(l)
            assert m, l
            res.append((m.group(2), m.group(1)))
    return res


def go_lines(out):
    return [l for l in out if l.startswith("GO: ")]


def final_go(out):
    gl = go_lines(out)
    assert gl, "\n".join(out)
    return gl[-1]


def summary_value(out, key):
    for l in out:
        if l.startswith(f"  {key}: "):
            return l.split(": ", 1)[1]
    raise AssertionError(f"{key} missing\n" + "\n".join(out))


# ---------------------------------------------------------------------------
# QA #1: fewest jumps first, warp distance only among equal jump counts
# ---------------------------------------------------------------------------

def test_turnur_jita_extra5_prefers_single_jump_entry():
    out = ok("--start", TURNUR, "--end", JITA, "--max-extra-gates", "5")
    msg = "\n".join(out)
    assert jumps(out) == [("Olettiers", "4.84")], msg
    assert "JUMP 4.84 LY: Olettiers (49K isotopes)" in out, msg
    assert "DOCK: Olettiers VII - Moon 2 - Expert Distribution Retail Center" in out, msg
    assert final_go(out) == (
        "GO: Olettiers (0.4) -> Ambeke (0.5) -> Faurent (0.5) -> Iyen-Oursta (0.8)"
        " -> Perimeter (1.0) -> Jita (0.9)"
    ), msg
    assert out[-7] == f"DOCK: {JITA}", msg
    assert summary_value(out, "End Fatigue") == "00:15", msg


def test_chardalane_osmeden_extra5_no_jump_needed():
    out = ok("--start", CHARDALANE, "--end", OSMEDEN, "--max-extra-gates", "5")
    assert out == [
        f"START: {CHARDALANE}",
        "UNDOCK",
        "GO: Chardalane (0.4) -> Adacyne (0.5) -> Osmeden (0.7)",
        f"DOCK: {OSMEDEN}",
        "SUMMARY:",
        "  End Cooldown: 00:00",
        "  End Fatigue: 00:00",
        "  Isotopes Used: 0K",
        "  Time Waiting: 00:00",
        "  Total LY: 0.00",
    ], "\n".join(out)


# ---------------------------------------------------------------------------
# QA #2: same entry selection on long routes and with --cloak / --range
# ---------------------------------------------------------------------------

def test_n5y_korazor_extra3_fewest_jumps():
    out = ok("--start", N5Y, "--end", KOR_AZOR, "-gates", "3")
    msg = "\n".join(out)
    names = [n for n, _ in jumps(out)]
    assert names == ["K3JR-J", "5ZXX-K", "Prism", "Ane", "Naguton"], msg
    lys = dict(jumps(out))
    assert lys["Prism"] == "9.45" and lys["Ane"] == "9.37" and lys["Naguton"] == "7.59", msg
    go = final_go(out)
    assert go.startswith("GO: Naguton (0.3) -> Sayartchen ("), msg
    assert go.endswith("Kor-Azor Prime (0.9)"), msg
    assert summary_value(out, "Total LY") == "38.13", msg


def test_su8a4_jita_extra3():
    out = ok("--start", SU8A4, "--end", JITA, "-gates", "3")
    msg = "\n".join(out)
    assert jumps(out) == [("Pertnineere", "2.93"), ("Ahbazon", "9.19")], msg
    assert final_go(out).startswith("GO: Ahbazon (0.4) -> Hykkota ("), msg
    assert final_go(out).endswith("Jita (0.9)"), msg
    assert summary_value(out, "Total LY") == "12.12", msg


def test_su8a4_jita_extra3_range5_cloak():
    out = ok("--start", SU8A4, "--end", JITA, "-gates", "3", "--range", "5", "--cloak")
    msg = "\n".join(out)
    assert jumps(out) == [("35-RK9", "2.12"), ("Leran", "4.81"), ("Ahbazon", "4.91")], msg
    gl = go_lines(out)
    assert len(gl) == 4, msg
    assert gl[0].startswith("GO: S-U8A4 (") and gl[0].endswith(" -> 6-U2M8 (-0.3)"), msg
    assert gl[1].startswith("GO: 35-RK9 (") and " -> IIRH-G (" in gl[1], msg
    assert gl[2].startswith("GO: Leran (") and " -> Pashanai (" in gl[2], msg
    assert gl[3].startswith("GO: Ahbazon (0.4) -> ") and gl[3].endswith("Jita (0.9)"), msg
    assert summary_value(out, "Total LY") == "11.84", msg


def test_su8a4_jita_extra20_range5_cloak():
    out = ok("--start", SU8A4, "--end", JITA, "-gates", "20", "--range", "5", "--cloak")
    msg = "\n".join(out)
    assert jumps(out) == [("Y9G-KS", "2.85"), ("Covryn", "1.60")], msg
    gl = go_lines(out)
    assert len(gl) == 3, msg
    assert gl[0].startswith("GO: S-U8A4 (") and gl[0].endswith(" -> 6-U2M8 (-0.3)"), msg
    assert gl[1].startswith("GO: Y9G-KS (") and " -> 97X-CH (" in gl[1], msg
    assert any(l.startswith("DOCK: Covryn VII - Moon 2") for l in out), msg
    last = gl[2]
    assert last.startswith("GO: Covryn (") and last.endswith("Jita (0.9)"), msg
    assert len(last[len("GO: "):].split(" -> ")) == 19, msg  # 18 gates
    assert summary_value(out, "Total LY") == "4.45", msg


def test_su8a4_jita_extra20_range5_no_cloak():
    out = ok("--start", SU8A4, "--end", JITA, "-gates", "20", "--range", "5")
    msg = "\n".join(out)
    assert jumps(out) == [("35-RK9", "2.64"), ("Covryn", "3.25")], msg
    assert final_go(out).startswith("GO: Covryn ("), msg
    assert final_go(out).endswith("Jita (0.9)"), msg
    assert summary_value(out, "Total LY") == "5.89", msg
