"""Cooperative cancellation for parallel trajectories (``scb-atdd run --workers N``).

Signals (Ctrl-C, SIGTERM) reach only the main thread. With several workers, the main
thread sets ``CANCEL``. Every long harness wait (claude -p, agent-test runs) polls it,
kills its own process group and raises ``Cancelled``. ``Cancelled`` subclasses
KeyboardInterrupt, so the state machine records it exactly like an interrupt in
sequential mode (INTERRUPTED_INFRA, resumable).
"""

from __future__ import annotations

import subprocess
import threading
import time

CANCEL = threading.Event()
POLL_SECONDS = 0.5


class Cancelled(KeyboardInterrupt):
    """The run was cancelled from the main thread."""


def wait(proc: subprocess.Popen, timeout: float) -> bool:
    """Wait for ``proc`` up to ``timeout`` seconds. True if it exited, False on timeout.

    Raises ``Cancelled`` (the caller kills the process group) once ``CANCEL`` is set.
    """
    deadline = time.monotonic() + timeout
    while True:
        if CANCEL.is_set():
            raise Cancelled("run cancelled")
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        try:
            proc.wait(timeout=min(POLL_SECONDS, left))
            return True
        except subprocess.TimeoutExpired:
            continue
