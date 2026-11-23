"""QA round 2 (process execution): detailed execution logging must be
visible on every command that spawns an external process, and the exit
code -1 warning must also be emitted when the tool is launched through an
intermediate launcher process (as QA does with `uv run`)."""
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "appctl.py"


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


def test_debug_cli_info_logs_detailed_execution(tmp_path):
    r = subprocess.run([sys.executable, str(APP), "--debug", "cli", "info"],
                       capture_output=True, text=True, timeout=30,
                       cwd=str(tmp_path), env=_env(tmp_path),
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    lower = r.stderr.lower()
    assert "return code: 0" in lower, r.stderr
    assert "stdout:" in lower, r.stderr
    assert lower.index("running command") < lower.index("return code"), r.stderr
    # `cli info` list format is vertical `Key: value` (QA round 15).
    assert re.search(r"Python version:?\s+\d+\.\d+", r.stdout), r.stdout


@pytest.mark.skipif(not hasattr(signal, "SIGCHLD"), reason="POSIX only")
def test_signal_warning_through_intermediate_launcher(tmp_path):
    launcher = (
        "import subprocess, sys; "
        "sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL))"
    )

    def ignore():
        signal.signal(signal.SIGCHLD, signal.SIG_IGN)

    r = subprocess.run(
        [sys.executable, "-c", launcher, sys.executable, str(APP),
         "site", "list"],
        capture_output=True, text=True, timeout=30, cwd=str(tmp_path),
        env=_env(tmp_path), stdin=subprocess.DEVNULL, preexec_fn=ignore)
    assert "Format: table" in r.stdout, (r.stdout, r.stderr)
    assert "Warning" in r.stderr and "signal" in r.stderr.lower(), r.stderr
