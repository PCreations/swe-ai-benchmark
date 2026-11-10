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


def acquire(lock: threading.Lock) -> None:
    """Take ``lock``, giving up with ``Cancelled`` once ``CANCEL`` is set."""
    while not lock.acquire(timeout=POLL_SECONDS):
        if CANCEL.is_set():
            raise Cancelled("run cancelled")


class Serialized:
    """Proxy that runs ``method`` of ``target`` under a lock shared by all workers.

    Hidden-test evaluations and agent-test runs are timing-sensitive (interactive tests wait for
    output with deadlines): run concurrently, the reference solution itself becomes flaky
    (calibration 2026-11-10). So only the agents run in parallel; test execution never overlaps.
    """

    def __init__(self, target, method: str, lock: threading.Lock) -> None:
        self._target, self._method, self._lock = target, method, lock

    def __getattr__(self, name):
        attr = getattr(self._target, name)
        if name != self._method:
            return attr

        def locked(*args, **kwargs):
            acquire(self._lock)
            try:
                return attr(*args, **kwargs)
            finally:
                self._lock.release()
        return locked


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
