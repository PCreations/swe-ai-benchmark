"""QA round 3 of the state-database checkpoint: checkpoint-4 regression
"exit code negative 1 warning" (still failing).

QA runs `site list` through `uv run` while SIGCHLD is ignored by the
process that started the launcher chain. The observed result was a normal
table on STDOUT and an empty STDERR: the non-halting signal handling
warning was missing.

`uv run` (and whatever wraps it) consists of several launcher layers, each
of which may install its own SIGCHLD handler. That resets the disposition
the tool inherits to the default, so the tool itself sees nothing unusual,
and the process that ignores SIGCHLD can sit more than two levels above it.
The signal handling configuration that makes a spawned exit status
unobtainable is still in effect for the invocation. The tool must emit the
warning no matter how many launcher layers sit between it and the process
that ignores SIGCHLD, and on any POSIX platform.
"""
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "appctl.py"

# Outermost process: ignores SIGCHLD, then starts the launcher chain.
OUTER = r"""
import signal, subprocess, sys
signal.signal(signal.SIGCHLD, signal.SIG_IGN)
subprocess.call([sys.executable, "-c", sys.argv[1]] + sys.argv[1:])
"""

# One launcher layer: installs its own SIGCHLD handler (as `uv run` does),
# then runs the next layer. argv: <layer-code> <remaining-layers> <app> ...
LAYER = r"""
import signal, subprocess, sys
signal.signal(signal.SIGCHLD, lambda *a: None)
code, remaining = sys.argv[1], int(sys.argv[2])
rest = sys.argv[3:]
if remaining > 0:
    cmd = [sys.executable, "-c", code, code, str(remaining - 1)] + rest
else:
    cmd = [sys.executable] + rest
sys.exit(subprocess.call(cmd))
"""


def _env(tmp_path):
    root = tmp_path / "appctl_root"
    (root / "config").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    env["HOME"] = str(home)
    env["APPCTL_ROOT_DIR"] = str(root)
    env["APPCTL_CONFIG_PATH"] = str(root / "config" / "config.yml")
    env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    return env


def _run_chain(tmp_path, layers, *args):
    # OUTER passes argv[1:] = [LAYER, str(layers-1), APP, args...] to the
    # first layer, which recurses until `layers` handler-installing launcher
    # processes sit between OUTER and the tool.
    return subprocess.run(
        [sys.executable, "-c", OUTER, LAYER, str(layers - 1), str(APP),
         *args],
        capture_output=True, text=True, timeout=50, cwd=str(tmp_path),
        env=_env(tmp_path), stdin=subprocess.DEVNULL)


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="POSIX only")
@pytest.mark.parametrize("layers", [2, 3])
def test_signal_warning_through_multi_layer_launcher(tmp_path, layers):
    r = _run_chain(tmp_path, layers, "site", "list")
    assert "Format: table" in r.stdout, (r.stdout, r.stderr)
    assert "Warning" in r.stderr, r.stderr
    assert "signal" in r.stderr.lower(), r.stderr


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="POSIX only")
def test_no_signal_warning_without_ignored_sigchld(tmp_path):
    # Control: the same multi-layer chain without anything ignoring
    # SIGCHLD must not produce the warning.
    plain_outer = OUTER.replace(
        "signal.signal(signal.SIGCHLD, signal.SIG_IGN)\n", "")
    r = subprocess.run(
        [sys.executable, "-c", plain_outer, LAYER, "2", str(APP),
         "site", "list"],
        capture_output=True, text=True, timeout=50, cwd=str(tmp_path),
        env=_env(tmp_path), stdin=subprocess.DEVNULL)
    assert "Format: table" in r.stdout, (r.stdout, r.stderr)
    assert "Warning" not in r.stderr, r.stderr
