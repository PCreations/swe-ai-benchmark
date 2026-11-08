"""Run the test suite in parallel when pytest-xdist is installed.

Most acceptance tests spend their time waiting on real timers (clipboard
time-to-live, password hide delay, inactivity lock), so running them in
parallel cuts the wall-clock time considerably. Without pytest-xdist the
suite simply runs serially.
"""
import os


def _workers() -> int:
    cpus = os.cpu_count() or 1
    return max(2, min(8, cpus * 2))


def pytest_load_initial_conftests(early_config, parser, args):
    if os.environ.get("PYTEST_XDIST_WORKER"):
        return
    try:
        import xdist  # noqa: F401
    except ImportError:
        return
    for arg in args:
        if arg.startswith("-n") or arg.startswith("--numprocesses"):
            return
    args[:] = ["-n", str(_workers())] + args
