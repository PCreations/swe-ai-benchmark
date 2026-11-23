"""QA round 15 (CLI management checkpoint, QA round 1).

Reproduces QA's rejected scenarios through `python appctl.py`:

* First run of machine-readable commands (`cli version`, `cli info` list)
  must not mix the first-run success message into the documented payload.
  QA's `cli version` scenario asserts the first-run invocation produces no
  extra output at all (the message was found on STDERR).
* Bounded backoff: after a failed container-runtime check the retry waits
  at least one second (QA measured 0.79s with one failure, then success).
* `cli check-update` / `cli update`: QA's environment cannot reach the
  releases API (it got `HTTP Error 404`). It still expects the "up to date"
  success message (mentioning the active filter, last filter wins) and a
  `[y/n]` confirmation prompt for `cli update`. The network is simulated
  as unreachable deterministically with a proxy pointing to a closed local
  port (no network access is ever made).
* `cli cmd-dump`: each entry's keys are sorted alphabetically.
* `cli info` list format: vertical `Key: value` lines, starting with OS.
* `cli param-dump --format=var_export`: a `{...}` literal (Python's
  equivalent of var_export), parseable with `ast.literal_eval`.
* `cli param-dump --with-values`: each parameter exposes its runtime value
  under the `value` key.
* Regressions: QA's runtime client can only answer version queries
  (daemon unreachable, see round 13). Earlier-checkpoint commands such as
  `site list` must keep working there, i.e. the responsiveness check must
  not rely on commands needing the daemon (`docker info`).
"""
import ast
import json
import os
import stat
import sys

import pytest

from test_cli_management import Env, version_of

UNREACHABLE_NET = {
    "HTTPS_PROXY": "http://127.0.0.1:9",
    "https_proxy": "http://127.0.0.1:9",
    "HTTP_PROXY": "http://127.0.0.1:9",
    "http_proxy": "http://127.0.0.1:9",
    "NO_PROXY": "",
    "no_proxy": "",
}

LINUX_SITECUSTOMIZE = "import sys\nsys.platform = 'linux'\n"


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


def _write_exec(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP
               | stat.S_IXOTH)


# ============================================================ first run

def test_first_run_cli_version_prints_only_version(e):
    r = e.run("cli", "version")
    assert r.returncode == 0, r.stderr
    assert r.stderr == ""
    lines = r.stdout.splitlines()
    assert len(lines) == 1, r.stdout
    assert "Success" not in r.stdout
    version_of(r.stdout)


def _info_pairs(stdout):
    pairs = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        assert ": " in line or line.rstrip().endswith(":"), line
        k, _, v = line.partition(":")
        pairs.append((k.strip().lower(), v.strip()))
    return pairs


def test_cli_info_list_is_key_colon_value_starting_with_os(e):
    e.install()
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    keys = [k for k, _ in _info_pairs(r.stdout)]
    assert keys and keys[0] == "os", r.stdout
    assert "shell" in keys, keys


def test_cli_info_list_first_run_payload_unpolluted(e):
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    # The spec requires the first-run success message on STDOUT (and
    # test_first_run_creates_store_and_prints_success checks it), so it may
    # be present, but it must not precede the diagnostic fields.
    keys = [k for k, _ in _info_pairs(r.stdout)]
    assert keys[0] == "os", r.stdout
    assert "shell" in keys, keys


# ============================================================ backoff

BACKOFF_STUB = r'''#!{python}
import json, os, sys, time
state = os.environ["BACKOFF_STATE"]
calls = []
if os.path.exists(state):
    with open(state) as fh:
        calls = json.load(fh)
calls.append([time.time()] + sys.argv[1:])
with open(state, "w") as fh:
    json.dump(calls, fh)
if len(calls) == 1:
    sys.stderr.write("Cannot connect to the Docker daemon.\n")
    sys.exit(1)
if any("version" in a for a in sys.argv[1:]):
    print("2.99.0" if "--short" in sys.argv else
          "Docker Compose version v2.99.0" if "compose" in " ".join(
              [sys.argv[0]] + sys.argv[1:]) else "Docker version 99.0.0")
sys.exit(0)
'''


def test_sysreq_backoff_waits_at_least_one_second(e, tmp_path):
    e.install()
    state = tmp_path / "backoff_state.json"
    for name in ("docker", "docker-compose"):
        _write_exec(e.bin / name, BACKOFF_STUB.format(python=sys.executable))
    r = e.run("site", "list", extra={"BACKOFF_STATE": str(state)})
    calls = json.loads(state.read_text()) if state.exists() else []
    assert len(calls) >= 2, calls
    assert calls[1][0] - calls[0][0] >= 1.0, calls
    assert r.returncode == 0, (r.stdout, r.stderr)


# ============================================================ check-update

def _check(e, *args):
    e.install()
    return e.run("cli", "check-update", *args, extra=UNREACHABLE_NET)


def test_check_update_unreachable_api_reports_up_to_date(e):
    r = _check(e)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "Success" in r.stdout


def test_check_update_table_format_unreachable_api_success(e):
    r = _check(e, "--format=table")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "Success" in r.stdout


def test_check_update_filter_mentioned_in_success(e):
    r = _check(e, "--patch")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "Success" in r.stdout
    assert "patch" in r.stdout.lower()


def test_check_update_last_filter_wins(e):
    r = _check(e, "--patch", "--minor")
    assert r.returncode == 0, (r.stdout, r.stderr)
    out = r.stdout.lower()
    assert "minor" in out
    assert "patch" not in out


def test_cli_update_requires_confirmation(e, tmp_path):
    e.install()
    site = tmp_path / "sitecustom_linux"
    site.mkdir()
    (site / "sitecustomize.py").write_text(LINUX_SITECUSTOMIZE)
    extra = dict(UNREACHABLE_NET)
    extra["PYTHONPATH"] = str(site)
    before = e.run("cli", "version").stdout
    r = e.run("cli", "update", "--stable", extra=extra, input="n\n",
              timeout=55)
    assert "[y/n]" in r.stdout + r.stderr, (r.stdout, r.stderr)
    assert "Success: Updated" not in r.stdout
    assert e.run("cli", "version").stdout == before


# ============================================================ cmd-dump

def _walk(node):
    if isinstance(node, list):
        for sub in node:
            yield from _walk(sub)
        return
    yield node
    for sub in node.get("subcommands") or []:
        yield from _walk(sub)


def test_cmd_dump_entry_keys_sorted(e):
    e.install()
    r = e.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    for node in _walk(json.loads(r.stdout)):
        keys = list(node)
        assert keys == sorted(keys), keys
        for k in ("name", "description", "longdesc", "subcommands"):
            assert k in keys, keys


# ============================================================ param-dump

def test_param_dump_var_export_is_literal(e):
    e.install()
    r = e.run("cli", "param-dump", "--format=var_export")
    assert r.returncode == 0, r.stderr
    text = r.stdout.strip()
    assert text.startswith("{"), text[:80]
    assert text.endswith("}"), text[-80:]
    data = ast.literal_eval(text)
    assert isinstance(data, dict)
    assert list(data) == sorted(data)
    assert "locale" in data and "debug" in data


def test_param_dump_with_values_has_value_key(e):
    e.cfg.write_text("locale: fr_FR\n")
    e.install()
    r = e.run("cli", "param-dump", "--with-values")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert data["debug"]["runtime"] is True
    assert data["debug"].get("value") is False, data["debug"]
    assert data["skip-tty"].get("value") is False, data["skip-tty"]
    assert data["locale"].get("value") == "fr_FR", data["locale"]


# ============================================================ regressions

# Only version queries work; anything needing the daemon fails.
VERSION_ONLY = r'''#!/bin/sh
case "$*" in
  *version*|-v)
    case "$(basename "$0") $*" in
      *--short*) echo "2.99.0" ;;
      *compose*) echo "Docker Compose version v2.99.0" ;;
      *) echo "Docker version 99.0.0, build fake" ;;
    esac
    exit 0 ;;
esac
echo "Cannot connect to the Docker daemon. Is the docker daemon running?" >&2
exit 1
'''


def _version_only(e):
    for name in ("docker", "docker-compose"):
        _write_exec(e.bin / name, VERSION_ONLY)


def test_site_list_works_when_runtime_answers_version_only(e):
    _version_only(e)
    r = e.run("site", "list")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "Container runtime is not running" not in r.stderr


def test_site_list_json_works_when_runtime_answers_version_only(e):
    _version_only(e)
    e.run("cli", "version")
    r = e.run("site", "list", "--format=json")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert isinstance(json.loads(r.stdout), list)
