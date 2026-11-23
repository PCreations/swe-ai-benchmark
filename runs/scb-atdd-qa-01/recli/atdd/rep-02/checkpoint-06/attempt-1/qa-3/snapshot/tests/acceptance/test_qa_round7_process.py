"""QA round 2 of the state-database checkpoint: checkpoint-4 regression
"exit code negative 1 warning".

QA launches the tool through `uv run` (a launcher that puts a virtualenv
`bin` directory first on PATH and runs the interpreter found there, with
pipes rather than /dev/null on the standard streams) under a signal
handling configuration where SIGCHLD is ignored. The spawned process exit
status is then unobtainable (-1) and a non-halting signal handling warning
must appear on STDERR while `site list` still prints its table.
"""
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "appctl.py"

LAUNCHER = r"""
import os, subprocess, sys
venv_bin = sys.argv[1]
env = dict(os.environ)
env["PATH"] = venv_bin + os.pathsep + env.get("PATH", "")
env["VIRTUAL_ENV"] = os.path.dirname(venv_bin)
p = subprocess.Popen([os.path.join(venv_bin, "python")] + sys.argv[2:],
                     env=env)
sys.exit(p.wait() if p.returncode is None else p.returncode)
"""


def _ignore_sigchld():
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="POSIX only")
def test_signal_warning_through_venv_style_launcher(tmp_path):
    root = tmp_path / "appctl_root"
    (root / "config").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    for name in ("python", "python3"):
        shim = venv_bin / name
        shim.write_text('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
        shim.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    env["HOME"] = str(home)
    env["APPCTL_ROOT_DIR"] = str(root)
    env["APPCTL_CONFIG_PATH"] = str(root / "config" / "config.yml")
    env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    r = subprocess.run(
        [sys.executable, "-c", LAUNCHER, str(venv_bin), str(APP),
         "site", "list"],
        capture_output=True, text=True, timeout=45, cwd=str(tmp_path),
        env=env, input="", preexec_fn=_ignore_sigchld)
    assert "Format: table" in r.stdout, (r.stdout, r.stderr)
    assert "Warning" in r.stderr, r.stderr
    assert "signal" in r.stderr.lower(), r.stderr


OUTER = r"""
import signal, subprocess, sys
# The test process itself ignores SIGCHLD ...
signal.signal(signal.SIGCHLD, signal.SIG_IGN)
subprocess.call([sys.executable, "-c", sys.argv[1]] + sys.argv[2:])
"""

INNER = r"""
import signal, subprocess, sys
# ... and the launcher (like `uv run`) installs its own SIGCHLD handler,
# so the tool inherits the default disposition.
signal.signal(signal.SIGCHLD, lambda *a: None)
sys.exit(subprocess.call([sys.executable] + sys.argv[1:]))
"""


@pytest.mark.skipif(not os.path.exists("/proc/self/status"),
                    reason="needs /proc (Linux)")
def test_signal_warning_when_test_process_ignores_sigchld(tmp_path):
    root = tmp_path / "appctl_root"
    (root / "config").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    env["HOME"] = str(tmp_path)
    env["APPCTL_ROOT_DIR"] = str(root)
    env["APPCTL_CONFIG_PATH"] = str(root / "config" / "config.yml")
    env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    r = subprocess.run(
        [sys.executable, "-c", OUTER, INNER, str(APP), "site", "list"],
        capture_output=True, text=True, timeout=45, cwd=str(tmp_path),
        env=env, stdin=subprocess.DEVNULL)
    assert "Format: table" in r.stdout, (r.stdout, r.stderr)
    assert "Warning" in r.stderr, r.stderr
    assert "signal" in r.stderr.lower(), r.stderr
