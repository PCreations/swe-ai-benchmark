"""QA round 11 (container operations checkpoint, QA round 3).

What QA's report tells us:

* `site delete` produced `docker-compose -p testexamplecom down -v`: no
  `-f` at all, i.e. QA's runtime layout contains no base compose file
  where the tool looks for one, yet compose-driven operations must always
  apply the base project compose definition first. The tool must therefore
  provide its own base definition (one always exists, even when the layout
  holds none), and pass it first, followed by overrides.
* QA checks the teardown for the literal `--volumes` option.
* The missing `custom-compose` scenario must warn and fall back to the
  default compose file, which therefore must exist and be applied.
* checkpoint-4 regression "exit code negative 1 warning": the container
  runtime ends with exit code -1 (a process calling `exit(-1)`, observed by
  the parent as status 255) while `site list` runs; the non-halting warning
  must still appear on STDERR and the table must still be printed.

The fake runtime and helpers are shared with test_qa_round10_runtime.py.
"""
import os
import stat
import sys

from test_qa_round10_runtime import (SITE, OVERRIDE_A, _setup, _run, _log,
                                     _dc, _files, _ups)


def _setup_no_base(tmp_path, config_text=""):
    root, work, env = _setup(tmp_path, config_text)
    (root / "services" / "docker-compose.yml").unlink()
    return root, work, env


def _compose_files_of(call):
    """Positions of -f files must precede the sub-command."""
    return _files(call)


# --------------------------------------------------------------------------
# Base compose definition always first, even without one in the layout
# --------------------------------------------------------------------------

def test_delete_without_layout_base_still_passes_base_compose(tmp_path):
    root, work, env = _setup_no_base(tmp_path)
    r = _run(work, env, "site", "delete", SITE, "--yes")
    assert r.returncode == 0, r.stdout + r.stderr
    downs = [c for c in _dc(_log(tmp_path)) if "down" in c]
    assert downs, "no `docker-compose ... down` call"
    files = _compose_files_of(downs[0])
    assert files, "no base compose file passed with -f: %r" % downs[0]
    assert os.path.isfile(files[0]), files[0]
    assert downs[0].index("-f") < downs[0].index("down")


def test_delete_tears_down_with_volumes_option(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _run(work, env, "site", "delete", SITE, "--yes")
    assert r.returncode == 0, r.stdout + r.stderr
    downs = [c for c in _dc(_log(tmp_path)) if "down" in c]
    assert downs, "no `docker-compose ... down` call"
    assert "--volumes" in downs[0], downs[0]


def test_create_without_layout_base_up_passes_base_first(tmp_path):
    root, work, env = _setup_no_base(tmp_path)
    (root / "services" / "zz-extra.yml").write_text(OVERRIDE_A)
    (root / "services" / "notes.txt").write_text("services: {}\n")
    r = _run(work, env, "site", "create", SITE, "--type=html",
             FAKE_STATE="missing")
    assert r.returncode == 0, r.stdout + r.stderr
    ups = _ups(_log(tmp_path))
    assert ups, "no `docker-compose ... up -d` call"
    files = _files(ups[-1])
    assert len(files) == 2, ups[-1]
    assert os.path.isfile(files[0])
    assert files[0] != os.path.realpath(root / "services" / "zz-extra.yml")
    assert files[1] == os.path.realpath(root / "services" / "zz-extra.yml")


def test_custom_compose_after_generated_base(tmp_path):
    custom = tmp_path / "custom.yml"
    custom.write_text(OVERRIDE_A)
    root, work, env = _setup_no_base(tmp_path, "custom-compose: %s\n" % custom)
    r = _run(work, env, "site", "create", SITE, "--type=html",
             FAKE_STATE="missing")
    assert r.returncode == 0, r.stdout + r.stderr
    ups = _ups(_log(tmp_path))
    assert ups
    files = _files(ups[-1])
    assert len(files) == 2, ups[-1]
    assert files[-1] == os.path.realpath(custom)


def test_missing_custom_compose_warns_and_uses_default_base(tmp_path):
    missing = tmp_path / "appctl_root" / "services" / "missing-compose.yml"
    root, work, env = _setup_no_base(tmp_path,
                                     "custom-compose: %s\n" % missing)
    r = _run(work, env, "site", "create", SITE, "--type=html",
             FAKE_STATE="missing")
    expected = ("Warning: File: %s does not exist. Falling back to default "
                "compose file." % missing)
    assert expected in r.stderr, r.stdout + r.stderr
    assert r.returncode == 0, r.stdout + r.stderr
    ups = _ups(_log(tmp_path))
    assert ups
    files = _files(ups[-1])
    assert len(files) == 1 and os.path.isfile(files[0]), ups[-1]


def test_skip_tty_exec_without_layout_base(tmp_path):
    root, work, env = _setup_no_base(tmp_path)
    r = _run(work, env, "site", "shell", SITE, "--command=ls",
             "--skip-tty=true")
    assert r.returncode == 0, r.stdout + r.stderr
    execs = [c for c in _dc(_log(tmp_path)) if "exec" in c]
    assert execs, "no `docker-compose exec` call"
    assert "-T" in execs[0]
    assert _files(execs[0]), "exec without base compose file: %r" % execs[0]


def test_boot_exited_container_starts_without_layout_base(tmp_path):
    root, work, env = _setup_no_base(tmp_path)
    r = _run(work, env, "site", "create", SITE, "--type=html",
             FAKE_STATE="exited")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = _log(tmp_path)
    assert [c for c in calls if c[:2] == ["docker", "start"]
            or c[:3] == ["docker", "container", "start"]], calls


# --------------------------------------------------------------------------
# checkpoint-4 regression: runtime exiting with -1
# --------------------------------------------------------------------------

def test_site_list_runtime_exit_minus_one_warns(tmp_path):
    root, work, env = _setup(tmp_path)
    fakebin = tmp_path / "fakebin"
    p = fakebin / "docker"
    p.write_text("#!%s\nimport sys\nsys.exit(-1)\n" % sys.executable)
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    r = _run(work, env, "site", "list")
    assert "Format: table" in r.stdout, r.stdout + r.stderr
    assert "Warning" in r.stderr, r.stderr
