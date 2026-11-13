"""Unit tests for compress helpers (no HTTP server needed)."""

import os
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

import market_tools as mt  # noqa: E402


@pytest.fixture(scope="module")
def sde():
    return mt.SDE(os.path.join(ROOT, "sde"))


@pytest.mark.parametrize(
    "name,variant",
    [
        ("Compressed Veldspar", "base"),
        ("Compressed Concentrated Veldspar", "plus5"),
        ("Compressed Dense Veldspar", "plus10"),
        ("Compressed Stable Veldspar", "plus15"),
        ("Compressed Scordite", "base"),
        ("Compressed Condensed Scordite", "plus5"),
        ("Compressed Massive Scordite", "plus10"),
        ("Compressed Glossy Scordite", "plus15"),
        ("Compressed Dark Ochre", "base"),
        ("Compressed Onyx Ochre", "plus5"),
    ],
)
def test_ore_variant(sde, name, variant):
    assert mt.ore_variant(sde, sde.type_by_name[name.lower()]) == variant


def test_repair_adds_missing_portion_and_drops_extra():
    cand = {
        "portion": 100,
        "unit_vol": 0.001,
        "orders": [(10.0, 100000, 1, 1)],
        "max_portions": 1000,
        "yield": {34: 362.52},
    }
    # 2 portions are short of 1000; 10 portions are wasteful -> both become 3.
    assert mt._repair([cand], [2], {34: 1000}, 0.0, 0.0) == [3]
    assert mt._repair([cand], [10], {34: 1000}, 0.0, 0.0) == [3]
