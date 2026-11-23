"""QA round 2 (checkpoint 6): `build all with stocks functionality
[ion_siege_real]`.

DeepDiff(actual, expected) reported by QA:
* `dictionary_item_removed: root['Crystallite Alloy']` -> the program prints a
  Crystallite Alloy row that the expected materials.csv does not contain;
* `values_changed` on `Datacore - Plasma Physics` end_amount.

QA's exact inputs are not available.  The scenario below (Datacore - Plasma
Physics in stock, Ion Siege Blaster II stock target above what the main job
yields) reproduces both symptoms: the program prints a `Crystallite Alloy`
row (surplus 100) and a Plasma Physics end_amount of 20.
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
    s.write_text("Datacore - Plasma Physics 100\n", encoding="utf-8")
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


def test_ion_siege_target_has_no_crystallite_alloy_row(tmp_path):
    mats = _materials(tmp_path)
    assert "Crystallite Alloy" not in mats, mats.get("Crystallite Alloy")


def test_ion_siege_target_plasma_physics_end_amount(tmp_path):
    mats = _materials(tmp_path)
    row = mats["Datacore - Plasma Physics"]
    assert row[3] == "100", row
    assert row[4] != "20", row
    assert mats["Ion Siege Blaster II"][4] == "20", mats["Ion Siege Blaster II"]
