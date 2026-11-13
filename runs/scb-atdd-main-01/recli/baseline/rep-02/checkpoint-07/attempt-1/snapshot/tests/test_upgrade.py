"""End-to-end checks of the upgrade flow using a fake container runtime."""
import os
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "appctl.py")

FAKE = r"""#!/bin/sh
echo "$@" >> "$FAKE_LOG"
case "$1 $2" in
  "compose version") echo "${FAKE_COMPOSE_VER:-2.20.0}"; exit 0;;
  "info --format") echo "$FAKE_ROOT"; exit 0;;
  "images --format") echo "appctl/php:v0.9.0"; exit 0;;
  "compose -f") case "$*" in *" up "*) [ -n "$FAKE_FAIL_UP" ] && exit 1;; esac; exit 0;;
  "pull "*) if [ -n "$FAKE_FAIL_PULL" ]; then case "$2" in *"$FAKE_FAIL_PULL"*) exit 1;; esac; fi; exit 0;;
esac
exit 0
"""


def setup():
    d = tempfile.mkdtemp(prefix="upg-", dir=os.environ.get("TMPDIR"))
    os.makedirs(os.path.join(d, "bin"))
    fake = os.path.join(d, "bin", "docker")
    with open(fake, "w") as fh:
        fh.write(FAKE)
    os.chmod(fake, 0o755)
    env = dict(os.environ, APPCTL_ROOT_DIR=os.path.join(d, "root"), FAKE_LOG=os.path.join(d, "log"),
               FAKE_ROOT=d, APPCTL_CONTAINER_RUNTIME=fake,
               APPCTL_PACKAGES_DIR=os.path.join(d, "pk"), APPCTL_MIGRATIONS_DIR=os.path.join(d, "mig"))
    for sub in ("pk/vend/ext/migrations/db", "mig/migrations/db", "mig/migrations/container", "proj"):
        os.makedirs(os.path.join(d, sub))
    mig = ("import appctl\n"
           "def up(): appctl.Database.get().set_option('m_' + __name__[-20:], 'yes')\n"
           "def down(): appctl.Database.get().delete_option('m_' + __name__[-20:])\n")
    for p in ("mig/migrations/db/20240101000000_init.py", "pk/vend/ext/migrations/db/20240101000000_init.py"):
        with open(os.path.join(d, p), "w") as fh:
            fh.write(mig)
    with open(os.path.join(d, "mig/migrations/container/20240102000000_c.py"), "w") as fh:
        fh.write("def up(): pass\n")
    with open(os.path.join(d, "proj/docker-compose.yml"), "w") as fh:
        fh.write("services:\n  php:\n    image: appctl/php:v0.9.0\n")
    return d, env


def run(env, *args, **extra):
    e = dict(env, **extra)
    return subprocess.run([sys.executable, APP] + list(args), env=e, capture_output=True, text=True)


def q(d, sql):
    c = sqlite3.connect(os.path.join(d, "root/db/appctl.sqlite"))
    try:
        r = c.execute(sql).fetchall()
        c.commit()
        return r
    finally:
        c.close()


def log(d):
    p = os.path.join(d, "log")
    return open(p).read() if os.path.exists(p) else ""


def prepare_old(d, env):
    # Fresh install without pending migrations needs no runtime calls.
    os.rename(os.path.join(d, "mig"), os.path.join(d, "mig.off"))
    os.rename(os.path.join(d, "pk"), os.path.join(d, "pk.off"))
    r = run(env, "cli", "version")
    assert r.returncode == 0, r.stderr
    assert log(d) == "", log(d)
    os.rename(os.path.join(d, "mig.off"), os.path.join(d, "mig"))
    os.rename(os.path.join(d, "pk.off"), os.path.join(d, "pk"))
    q(d, "update options set value='0.9' where key='version'")
    q(d, "insert into projects(name, path) values('p1', '%s')" % os.path.join(d, "proj"))


def test_success():
    d, env = setup()
    prepare_old(d, env)
    r = run(env, "cli", "version", APPCTL_VERSION="1.1.0")
    assert r.returncode == 0, r.stderr
    names = sorted(x[0] for x in q(d, "select name from migrations"))
    assert names == ["appctl:20240101000000_init", "appctl:20240102000000_c",
                     "vend/ext:20240101000000_init"], names
    assert "v1.0.0" in open(os.path.join(d, "proj/docker-compose.yml")).read()
    opts = dict(q(d, "select key, value from options"))
    assert opts["version"] == "1.1.0" and opts["appctl/php"] == "v1.0.0"
    L = log(d)
    assert "pull appctl/php:v1.0.0" in L and "network prune" in L and "image prune" in L, L
    # second run: nothing to do
    open(os.path.join(d, "log"), "w").close()
    r = run(env, "cli", "version", APPCTL_VERSION="1.1.0")
    assert r.returncode == 0 and log(d) == "", log(d)


def test_migration_failure_rolls_back():
    d, env = setup()
    prepare_old(d, env)
    with open(os.path.join(d, "mig/migrations/db/20240105000000_bad.py"), "w") as fh:
        fh.write("def up(): raise RuntimeError('boom')\n")
    r = run(env, "cli", "version", APPCTL_VERSION="1.1.0")
    assert r.returncode == 1
    assert "There was some error while migrating. Please check logs." in r.stderr, r.stderr
    assert q(d, "select * from migrations") == []
    opts = dict(q(d, "select key, value from options"))
    assert opts["version"] == "0.9" and not any(k.startswith("m_") for k in opts), opts


def test_pull_failure_restores():
    d, env = setup()
    prepare_old(d, env)
    r = run(env, "cli", "version", APPCTL_VERSION="1.1.0", FAKE_FAIL_PULL="appctl/php")
    assert r.returncode == 1
    assert "Unable to pull appctl/php. Please check logs for more details." in r.stderr, r.stderr
    assert q(d, "select * from migrations") == []
    assert "v0.9.0" in open(os.path.join(d, "proj/docker-compose.yml")).read()


def test_project_up_failure_restores():
    d, env = setup()
    prepare_old(d, env)
    r = run(env, "cli", "version", APPCTL_VERSION="1.1.0", FAKE_FAIL_UP="1")
    assert r.returncode == 1
    assert "v0.9.0" in open(os.path.join(d, "proj/docker-compose.yml")).read()
    assert q(d, "select * from migrations") == []


def test_disk_space_blocks_mutation():
    d, env = setup()
    prepare_old(d, env)
    code = ("import sys; sys.argv=['appctl']; sys.path.insert(0, %r); import appctl; "
            "sys.modules['appctl']=appctl; appctl.MIN_DISK_SPACE = 1 << 62; "
            "sys.exit(appctl.main(['cli','version']))" % os.path.dirname(APP))
    r = subprocess.run([sys.executable, "-c", code], env=dict(env, APPCTL_VERSION="1.1.0"),
                       capture_output=True, text=True)
    assert r.returncode == 1 and "minimum 5GB disk space is required" in r.stderr, r.stderr
    assert q(d, "select * from migrations") == []
    assert "pull" not in log(d)


def test_compose_upgrade_failure_preserves():
    d, env = setup()
    prepare_old(d, env)
    plugin = os.path.join(d, "plugin")
    with open(plugin, "w") as fh:
        fh.write("old")
    r = run(env, "cli", "version", APPCTL_VERSION="1.1.0", FAKE_COMPOSE_VER="1.29.2",
            APPCTL_COMPOSE_PLUGIN_PATH=plugin, APPCTL_COMPOSE_DOWNLOAD_URL=os.path.join(d, "nope"))
    assert r.returncode == 0, r.stderr
    assert "Unable to upgrade compose tool" in r.stderr
    assert open(plugin).read() == "old"
    assert [x for x in os.listdir(d) if x.startswith(".compose-")] == []


def test_missing_migration_file():
    d, env = setup()
    prepare_old(d, env)
    os.symlink(os.path.join(d, "gone.py"), os.path.join(d, "mig/migrations/db/20240109000000_x.py"))
    r = run(env, "cli", "version", APPCTL_VERSION="1.1.0")
    # dangling symlink is not a regular file: it is not discovered at all
    assert r.returncode == 0, r.stderr


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
