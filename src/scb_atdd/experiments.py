"""Experimental allocation: deterministic, counterbalanced run order.

The unit is the trajectory ``(problem, arm, repetition)``. Trajectories are run
one at a time, to completion (one live workspace at a time). Blocks
``(problem, repetition)`` are shuffled with ``run_order_seed``; within a block
the arm order alternates between consecutive blocks (AB, BA, AB, ...), so each
arm goes first in half of the blocks (±1). The seed orders runs; it does not
control the model, which exposes no seed.
"""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass(frozen=True, order=True)
class TrajectoryKey:
    problem: str
    arm: str
    repetition: int

    @property
    def rep_dir(self) -> str:
        return f"rep-{self.repetition:02d}"

    def as_dict(self) -> dict:
        return {"problem": self.problem, "arm": self.arm, "repetition": self.repetition}


def build_schedule(problems: list[str], arms: list[str], repetitions: int, seed: int) -> list[TrajectoryKey]:
    rng = random.Random(seed)
    blocks = [(p, r) for p in sorted(problems) for r in range(1, repetitions + 1)]
    rng.shuffle(blocks)
    base = list(arms)
    if len(base) > 1 and rng.random() < 0.5:
        base.reverse()
    schedule = []
    for i, (problem, rep) in enumerate(blocks):
        order = base if i % 2 == 0 else list(reversed(base))
        schedule += [TrajectoryKey(problem, arm, rep) for arm in order]
    return schedule
