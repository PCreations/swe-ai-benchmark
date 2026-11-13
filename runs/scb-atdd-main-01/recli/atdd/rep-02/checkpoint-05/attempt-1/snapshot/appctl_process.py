"""External process execution for appctl."""

import json
import os
import shlex
import subprocess
import sys
import time

from appctl_output import OUT


class ProcessRun:
    """Structured result of an executed command."""

    def __init__(self, command, stdout, stderr, return_code, run_time, cwd=None):
        self.command = command
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code
        self.run_time = run_time
        self.cwd = cwd

    @property
    def ok(self):
        return self.return_code == 0

    def __repr__(self):
        return "<ProcessRun rc=%s time=%.3fs>" % (self.return_code,
                                                  self.run_time)


def _cmd_text(command):
    if isinstance(command, (list, tuple)):
        return " ".join(shlex.quote(str(c)) for c in command)
    return str(command)


def obfuscate(text, secrets=None):
    text = str(text)
    for s in secrets or ():
        if s is None or str(s) == "":
            continue
        text = text.replace(str(s), "******")
    return text


def _debug(text, secrets):
    OUT.debug_msg(obfuscate(text, secrets), "exec")


def proc_run(command, obfuscate_list=None, cwd=None, env=None,
             stdin_data=None):
    """Run a command and return a ProcessRun (detailed execution)."""
    secrets = list(obfuscate_list or [])
    _debug("Running command: %s" % _cmd_text(command), secrets)
    shell = not isinstance(command, (list, tuple))
    start = time.monotonic()
    try:
        cp = subprocess.run(command, shell=shell, cwd=cwd, env=env,
                            input=stdin_data, capture_output=True, text=True)
        stdout, stderr, rc = cp.stdout or "", cp.stderr or "", cp.returncode
    except OSError as e:
        stdout, stderr, rc = "", str(e), 127
    run_time = time.monotonic() - start
    if stdout.strip():
        _debug("STDOUT: %s" % stdout.rstrip("\n"), secrets)
    if stderr.strip():
        _debug("STDERR: %s" % stderr.rstrip("\n"), secrets)
    _debug("RETURN CODE: %d" % rc, secrets)
    if rc == -1:
        OUT.warning("The command exited with code -1. This may indicate a "
                    "signal handling configuration issue (e.g. SIGCHLD "
                    "being ignored).")
    return ProcessRun(command, stdout, stderr, rc, run_time, cwd)


def proc_ok(command, obfuscate_list=None, cwd=None, env=None):
    """Run a command and return True on success (success-only view)."""
    return proc_run(command, obfuscate_list, cwd, env).return_code == 0


def run_appctl(args, parse="", cwd=None, obfuscate_list=None, runtime=None,
               exit_on_error=False):
    """Re-dispatch an appctl command as a child process.

    Preserves the config file path (via environment) and global flags.
    With parse == "json", stdout is deserialized as JSON.
    """
    script = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] \
        else os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "appctl.py")
    if not script.endswith(".py") or not os.path.isfile(script):
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "appctl.py")
    if isinstance(args, str):
        args = shlex.split(args)
    argv = [sys.executable, script] + list(args)
    for key, value in (runtime or {}).items():
        if any(a == "--%s" % key or str(a).startswith("--%s=" % key)
               or a == "--no-%s" % key for a in args):
            continue
        if value is True:
            argv.append("--%s" % key)
        elif value is False:
            argv.append("--no-%s" % key)
        elif value is not None:
            argv.append("--%s=%s" % (key, value))
    env = dict(os.environ)
    from appctl_config import global_config_path
    env["APPCTL_CONFIG_PATH"] = global_config_path()
    result = proc_run(argv, obfuscate_list, cwd, env)
    if exit_on_error and result.return_code:
        sys.stderr.write(result.stderr)
        sys.exit(result.return_code)
    if parse == "json":
        try:
            return json.loads(result.stdout)
        except ValueError:
            return None
    return result
