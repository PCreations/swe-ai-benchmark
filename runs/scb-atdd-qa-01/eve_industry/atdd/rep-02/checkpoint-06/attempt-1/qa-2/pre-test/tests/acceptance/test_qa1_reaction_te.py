"""QA round 1: TE applies to Reactions run time too (only ME is manufacturing-only).

Spec: "Only Manufacturing jobs are impacted by this [ME]. Not Reactions."
That restriction is stated for ME only; TE affects the time of any job.
QA scenario "fernite carbide te10" expects 180 min -> 162 min.
"""
from helpers import parse_block, run_cli
from test_recipe_efficiency import sde  # noqa: F401  (synthetic SDE fixture)


def _recipe(*args, **kwargs):
    proc = run_cli("recipe", *args, **kwargs)
    assert proc.returncode == 0, proc.stderr
    return parse_block(proc.stdout)


def test_fernite_carbide_te10_reduces_reaction_time():
    base = _recipe("Fernite Carbide")
    assert base["activity"] == "Reactions"
    assert base["run_time"] == "180"
    b = _recipe("Fernite Carbide", "-te", "10")
    assert b["activity"] == "Reactions"
    assert b["run_time"] == "162"  # 10800 s * 0.9 = 9720 s


def test_fernite_carbide_te20_long_flag_and_me_still_ignored():
    b = _recipe("Fernite Carbide", "--time-efficiency", "20",
                "--material-efficiency", "10")
    assert b["run_time"] == "144"  # 10800 s * 0.8 = 8640 s
    assert b["rows"] == [
        ("Ceramic Powder", "100", "Yes"),
        ("Fernite Alloy", "100", "Yes"),
        ("Hydrogen Fuel Block", "5", "Yes"),
    ]


def test_synthetic_reaction_te(sde):  # noqa: F811
    # Gamma Thing Reaction Formula: 3600 s
    assert _recipe("Gamma Thing", sde=sde)["run_time"] == "60"
    assert _recipe("Gamma Thing", "-te", "10", sde=sde)["run_time"] == "54"
    assert _recipe("Gamma Thing", "-te", "20", sde=sde)["run_time"] == "48"
