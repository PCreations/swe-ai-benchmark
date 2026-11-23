"""QA round 3 (checkpoint 6): `build all with stocks functionality
[ion_siege_real]` still fails with a Datacore - Plasma Physics end_amount
mismatch (and a Crystallite Alloy row).

QA's inputs are not available.  The datacore end amount can only differ if the
number of invention attempts differs.  The program rounds invention attempts
up separately for the main job and for the stock target of the same T2 item
(ceil(2 / 0.4675) + ceil(4 / 0.4675) = 5 + 9 = 14 attempts), wasting attempts.
All invented BPCs of the same blueprint come from one pool of attempts, so
the 6 successes needed take ceil(6 / 0.4675) = 13 attempts (8 datacores each).

Scenario: main build `Ion Siege Blaster II 1 None x10` (2 BPCs of 5 runs),
target 20 more Ion Siege Blaster II (4 BPCs), 120 Plasma Physics datacores in
stock -> 13 * 8 = 104 used, 16 left (the program currently leaves 8).
"""
import csv

from helpers import run_cli

CONFIG = (
    "split_days: 30\n\n"
    "component_bpo_defaults: \n  me: 10\n  te: 20\n\n"
    "te_bonus: 20\ninvention_skill: 3\n"
)


def _materials(tmp_path):
    cfg = tmp_path / "build.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    s = tmp_path / "stocks.txt"
    s.write_text("Datacore - Plasma Physics 120\n", encoding="utf-8")
    t = tmp_path / "targets.txt"
    t.write_text("Ion Siege Blaster II 20\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    proc = run_cli("plan", "Ion Siege Blaster II 1 None x10", "--build-all",
                   "--config", str(cfg), "--output", str(out),
                   "--stocks", str(s), "--targets", str(t))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    with open(out / "materials.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["name", "to_buy", "buy_volume", "start_amount",
                       "end_amount"]
    return {r[0]: r for r in rows[1:]}


def test_invention_attempts_pooled_plasma_physics_end_amount(tmp_path):
    mats = _materials(tmp_path)
    assert mats["Datacore - Plasma Physics"] == [
        "Datacore - Plasma Physics", "0", "0.0", "120", "16"]


def test_invention_attempts_pooled_quantum_physics_bought(tmp_path):
    mats = _materials(tmp_path)
    assert mats["Datacore - Quantum Physics"] == [
        "Datacore - Quantum Physics", "104", "10.4", "0", "0"]
