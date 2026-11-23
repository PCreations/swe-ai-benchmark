"""QA round 2 (checkpoint: containers, volumes, networks, compose).

QA's report shows that, in QA's environment, compose-driven operations never
invoked `docker-compose` at all: `site create` ran the network / volume /
container steps but no `up`, `site delete` never ran `down`, no `exec` was
issued (so `skip-tty` could not be observed), and the custom-compose merge
scenarios saw no compose call.

Root cause reproduced here: QA starts from a *fresh* tool root
(`APPCTL_ROOT_DIR` with no pre-seeded compose file in it, and no compose file
in the working directory). The specification says compose-driven operations
must always combine "the base project compose definition" with optional
overrides, so the base definition is the tool's own and must exist without
the user providing one. The current implementation silently skips compose
when it finds no compose file in its layout.

These tests use the same fake runtime as test_qa_round6_containers.py, but
remove the pre-seeded `<root>/services` directory so the tool starts from an
empty root, as QA's scenarios do.
"""
import csv
import io
import json
import os
import shutil

import pytest

from test_qa_round6_containers import Env, OVERRIDE_COMPOSE, SITE, file_args


@pytest.fixture
def fresh(tmp_path):
    env = Env(tmp_path)
    shutil.rmtree(env.services)
    return env


def _up_calls(env):
    return [c for c in env.compose_calls() if " up" in f" {c} "]


def _down_calls(env):
    return [c for c in env.compose_calls() if " down" in f" {c} "]


def _exec_calls(env):
    return [c for c in env.compose_calls() if " exec " in f" {c} "]


def test_fresh_root_site_create_runs_compose_up_detached_with_base_file(fresh):
    r = fresh.create()
    assert r.returncode == 0, r.stderr
    up = _up_calls(fresh)
    assert up, f"Compose-driven operations must invoke docker-compose; calls: {fresh.calls()}"
    assert up[0].startswith("docker-compose "), up[0]
    assert " -d" in f" {up[0]} " or "--detach" in up[0], up[0]
    files = file_args(up[0])
    assert files, f"base compose definition must be passed with -f: {up[0]}"
    assert os.path.isabs(files[0]), files


def test_fresh_root_configured_custom_compose_applies_after_base(fresh):
    custom = fresh.tmp / "custom-compose.yml"
    custom.write_text(OVERRIDE_COMPOSE)
    fresh.project_config(f"custom-compose: {custom}\n")
    r = fresh.create()
    assert r.returncode == 0, r.stderr
    up = _up_calls(fresh)
    assert up, f"Compose-driven operations must invoke docker-compose; calls: {fresh.calls()}"
    files = file_args(up[0])
    assert len(files) == 2, up[0]
    assert files[-1] == str(custom), up[0]
    assert files[0] != str(custom), up[0]


def test_fresh_root_missing_custom_compose_warns_and_falls_back_to_base(fresh):
    missing = fresh.root / "services" / "missing-compose.yml"
    fresh.project_config(f"custom-compose: {missing}\n")
    r = fresh.create()
    msg = f"Warning: File: {missing} does not exist. Falling back to default compose file."
    assert msg in r.stderr, r.stderr
    assert r.returncode == 0, r.stderr
    up = _up_calls(fresh)
    assert up, f"Compose-driven operations must invoke docker-compose; calls: {fresh.calls()}"
    files = file_args(up[0])
    assert len(files) == 1 and files[0] != str(missing), up[0]


def test_fresh_root_site_delete_tears_down_with_volumes(fresh):
    assert fresh.create().returncode == 0
    before = len(fresh.calls())
    r = fresh.run("site", "delete", SITE, "--yes")
    assert r.returncode == 0, r.stderr
    down = [c for c in fresh.calls()[before:]
            if c.startswith("docker-compose") and " down" in f" {c} "]
    assert down, fresh.calls()[before:]
    assert " -v" in f" {down[0]} " or "--volumes" in down[0], down[0]


@pytest.mark.parametrize("value", ["true", "'yes'", "'1'"])
def test_fresh_root_skip_tty_truthy_disables_tty(fresh, value):
    fresh.project_config(f"skip-tty: {value}\n")
    r = fresh.create()
    assert r.returncode == 0, r.stderr
    ex = _exec_calls(fresh)
    assert ex, fresh.calls()
    assert all(" -T " in f" {c} " for c in ex), ex


def test_fresh_root_skip_tty_flag_passed(fresh):
    r = fresh.run("site", "create", SITE, "--type=html", "--skip-tty")
    assert r.returncode == 0, r.stderr
    ex = _exec_calls(fresh)
    assert ex, fresh.calls()
    assert all(" -T " in f" {c} " for c in ex), ex


def test_fresh_root_project_naming_prefix_shared_by_compose_network_volumes(fresh):
    r = fresh.create()
    assert r.returncode == 0, r.stderr
    created = [c.split()[-1] for c in fresh.calls()
               if c.startswith("docker network create") or c.startswith("docker volume create")]
    assert created, fresh.calls()
    prefixes = {n.replace("-network", "").split("_")[0] for n in created}
    assert len(prefixes) == 1, created
    prefix = prefixes.pop()
    up = _up_calls(fresh)
    assert up, fresh.calls()
    toks = up[0].split()
    project = None
    for i, t in enumerate(toks):
        if t in ("-p", "--project-name") and i + 1 < len(toks):
            project = toks[i + 1]
        elif t.startswith("--project-name="):
            project = t.split("=", 1)[1]
    assert project is not None and project.startswith(prefix), up[0]


def test_fresh_root_site_config_services_lists_base_services(fresh):
    r = fresh.run("site", "config", "--services")
    assert r.returncode == 0, r.stderr
    names = r.stdout.split()
    assert names, r.stdout
    assert len(names) == len(set(names)), names


def test_fresh_root_csv_serializes_complex_values_as_json_strings(fresh):
    assert fresh.create().returncode == 0
    r = fresh.run("site", "update", SITE, "--title=T", '--meta={"k":"v"}', '--tags=["a","b"]')
    assert r.returncode == 0, r.stderr
    r = fresh.run("site", "list", "--format=csv", "--fields=name,tags,meta")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    data = [row for row in rows[1:] if row and row[0] == SITE]
    assert data, rows
    assert json.loads(data[0][1]) == ["a", "b"]
    assert json.loads(data[0][2]) == {"k": "v"}
