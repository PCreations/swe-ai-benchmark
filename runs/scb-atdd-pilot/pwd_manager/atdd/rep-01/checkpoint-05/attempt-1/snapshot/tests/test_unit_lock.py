import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pwd_manager as pm  # noqa: E402


@pytest.fixture(autouse=True)
def _reset():
    saved = dict(pm.settings)
    yield
    pm.settings.update(saved)
    pm.set_lock_timer(False)


@pytest.mark.skipif(not pm._HAS_ALARM, reason="needs SIGALRM")
def test_idle_guard_raises_when_armed_and_idle():
    pm.settings["auto_lock"] = 1
    pm.set_lock_timer(True)
    with pytest.raises(pm.VaultLocked):
        with pm._idle_guard():
            time.sleep(3)


def test_idle_guard_inactive_while_locked():
    pm.settings["auto_lock"] = 1
    pm.set_lock_timer(False)
    with pm._idle_guard():
        time.sleep(1.2)


def test_idle_guard_quick_input_does_not_lock():
    pm.settings["auto_lock"] = 5
    pm.set_lock_timer(True)
    with pm._idle_guard():
        pass
