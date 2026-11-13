"""Unit tests for the revertable-steps engine and semver comparison."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import upgrade  # noqa: E402


class _Log:
    def __init__(self):
        self.lines = []

    def log(self, text):
        self.lines.append(text)


def test_rollback_reverse_skips_missing_undo_and_survives_undo_failure():
    calls, log = [], _Log()

    def bad_undo():
        calls.append("undo2")
        raise RuntimeError("undo broke")

    def fail():
        raise RuntimeError("step broke")

    steps = upgrade.RevertableSteps(log)
    steps.add("s1", lambda: calls.append("do1"), lambda: calls.append("undo1"))
    steps.add("s2", lambda: calls.append("do2"), bad_undo)
    steps.add("s3", lambda: calls.append("do3"))  # no undo
    steps.add("s4", fail, lambda: calls.append("undo4"))
    with pytest.raises(RuntimeError, match="step broke"):
        steps.execute()
    assert calls == ["do1", "do2", "do3", "undo2", "undo1"]
    assert any("undo broke" in l for l in log.lines)


@pytest.mark.parametrize("a,b,lt", [
    ("Docker Compose version v1.29.2", "2.0.0", True),
    ("v2.0.0", "2.0.0", False),
    ("2.10.0", "2.9.0", False),
    ("2.0.0-rc1", "2.0.0", True),
])
def test_semver_lt(a, b, lt):
    assert upgrade.semver_lt(a, b) is lt
