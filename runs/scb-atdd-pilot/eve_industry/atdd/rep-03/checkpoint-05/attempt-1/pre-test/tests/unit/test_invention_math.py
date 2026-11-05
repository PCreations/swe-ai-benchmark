import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from industry import relic_quality, skill_multiplier, sorted_decryptors, success_chance  # noqa: E402

SKILLS = ["Mechanical Engineering", "Plasma Physics", "Sleeper Encryption Methods"]


def test_tie_rounding_matches_reference():
    mult = skill_multiplier(SKILLS, 5)
    assert f"{success_chance(0.21, mult, 0) * 100:.2f}" == "30.63"
    assert f"{success_chance(0.21, mult, 80) * 100:.2f}" == "55.12"
    assert f"{success_chance(0.26, mult, -10) * 100:.2f}" == "34.13"


def test_clamped():
    assert success_chance(0.9, 2.0, 90) == 1.0


def test_relic_quality_and_decryptor_order():
    assert relic_quality("Malfunctioning Thruster Sections")[0] == 1
    assert relic_quality("Small Wrecked Hull Section")[0] == 2
    assert relic_quality("Proteus") is None
    names = [d[0] for d in sorted_decryptors()]
    assert names[0] == "None" and names[-1] == "Symmetry Decryptor"
