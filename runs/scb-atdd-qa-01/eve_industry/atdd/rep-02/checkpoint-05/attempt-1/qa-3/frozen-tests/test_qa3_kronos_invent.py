"""QA round 3: `build all functionality [kronos_invent]`.

QA's scenario builds an invented Kronos with --build-all and compares the
whole materials.csv; the only mismatch reported was

    Nitrogen Fuel Block end_amount: delivered 10, expected 6

The delivered code consumes fuel blocks strictly in multiples of 5 per
reaction run and produces 40 per fuel block run, so it can never report a
Nitrogen Fuel Block surplus of 6.  This test reproduces QA's scenario with
the spec's example config (the Kronos counts for which the delivered code
reports exactly the surplus of 10 that QA observed) and checks the value QA
expects.
"""
import csv

import pytest

from helpers import run_cli

CONFIG = (
    "split_days: {split}\n"
    "component_bpo_defaults:\n  me: 10\n  te: 20\n"
    "te_bonus: 20\ninvention_skill: 3\n"
)


def _materials(tmp_path, build, split):
    cfg = tmp_path / "build.yaml"
    cfg.write_text(CONFIG.format(split=split), encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    proc = run_cli("plan", build, "--build-all", "--config", str(cfg),
                   "--output", str(out))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    with open(out / "materials.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["name", "to_buy", "buy_volume", "start_amount",
                       "end_amount"]
    return {r[0]: r for r in rows[1:]}


@pytest.mark.parametrize("split", [3])
def test_kronos_invent_nitrogen_fuel_block_surplus(tmp_path, split):
    mats = _materials(tmp_path, "Kronos 1 None x6", split)
    row = mats["Nitrogen Fuel Block"]
    assert row[1] == "0", row
    assert row[4] == "6", row
