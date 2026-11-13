import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from hauling import Contract, bankers, exact_route, fmt_isk_m, insertion_route, tidy  # noqa: E402


def test_bankers_rounding():
    assert str(bankers(1.125)) == "1.12"
    assert str(bankers(1.135)) == "1.14"
    assert fmt_isk_m(2_250_000) == "2.25M"


class FakeLegs:
    """Locations on a line: jumps = |a - b|, 60s per jump."""

    def get(self, a, b):
        j = abs(int(a) - int(b))
        return (60.0 * j, j, None)


class FakeShip:
    cargo_size = 100.0
    move_cargo = 1.0


def _cons():
    return [Contract(1, {"start": "0", "end": "2", "m3": 60, "reward": 1, "issuer": "a"}),
            Contract(2, {"start": "1", "end": "3", "m3": 60, "reward": 1, "issuer": "b"})]


def test_exact_route_respects_capacity():
    cons = _cons()
    seq = exact_route([0, 1], cons, "0", FakeLegs(), FakeShip(), float("inf"))
    # Both cannot be carried together (120 > 100): first must be unloaded first.
    assert seq.index(("U", 0)) < seq.index(("L", 1))


def test_insertion_matches_feasible_route():
    cons = _cons()
    seq = insertion_route([("L", 0), ("U", 0)], 1, cons, "0", FakeLegs(), FakeShip(), float("inf"))
    assert seq == [("L", 0), ("U", 0), ("L", 1), ("U", 1)]
    assert tidy(seq, cons, {0: 0, 1: 1}) == seq
