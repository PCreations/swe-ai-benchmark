"""Versioned migrations discovered from installed extensions.

Convention: `<APPCTL_PACKAGES_DIR>/<package>/migrations/<type>/<name>.py`
with `<type>` in {db, container}; each module defines `up()` and `down()`.
History rows identify a migration by source and name.
"""
import sqlite3

from test_upgrade_infrastructure import (_setup, _run, _db, _installed,
                                         _options, UPGRADE_ERR, OLD_VERSION)

MIG = '''import os
LOG = {log!r}
def up():
    with open(LOG, "a") as fh:
        fh.write("up {ident}\\n")
    if {fail}:
        raise RuntimeError("boom")
def down():
    with open(LOG, "a") as fh:
        fh.write("down {ident}\\n")
'''


def _add(packages, pkg, type_, name, log, fail=False):
    d = packages / pkg / "migrations" / type_
    d.mkdir(parents=True, exist_ok=True)
    (d / (name + ".py")).write_text(MIG.format(
        log=str(log), ident="%s:%s" % (pkg, name), fail=fail))


def _history(root):
    con = sqlite3.connect(str(_db(root)))
    try:
        return sorted((r[0], r[1]) for r in con.execute(
            "SELECT migration, type FROM migrations"))
    finally:
        con.close()


def test_migrations_run_in_order_and_are_recorded(tmp_path):
    root, work, env, version, keys = _installed(tmp_path)
    packages = tmp_path / "packages"
    log = tmp_path / "mig.log"
    _add(packages, "beta", "db", "002_b", log)
    _add(packages, "alpha", "db", "002_b", log)
    _add(packages, "alpha", "db", "001_a", log)
    _add(packages, "alpha", "container", "000_c", log)
    env["APPCTL_PACKAGES_DIR"] = str(packages)
    r = _run(work, env, "cli", "version")
    assert r.returncode == 0, r.stdout + r.stderr
    assert log.read_text().splitlines() == [
        "up alpha:001_a", "up alpha:002_b", "up beta:002_b",
        "up alpha:000_c"]
    hist = _history(root)
    assert len(hist) == 4
    assert len({h[0] for h in hist}) == 4, hist
    # Already applied migrations are not run again.
    con = sqlite3.connect(str(_db(root)))
    con.execute("UPDATE options SET value = ? WHERE key = ?",
                (OLD_VERSION, keys[0]))
    con.commit()
    con.close()
    r = _run(work, env, "cli", "version")
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(log.read_text().splitlines()) == 4


def test_failed_migration_rolls_back_batch(tmp_path):
    root, work, env, version, keys = _installed(tmp_path)
    packages = tmp_path / "packages"
    log = tmp_path / "mig.log"
    _add(packages, "alpha", "db", "001_a", log)
    _add(packages, "alpha", "db", "002_b", log)
    _add(packages, "alpha", "db", "003_c", log, fail=True)
    env["APPCTL_PACKAGES_DIR"] = str(packages)
    r = _run(work, env, "cli", "version")
    assert r.returncode == 1, r.stdout + r.stderr
    assert UPGRADE_ERR in r.stderr
    assert log.read_text().splitlines() == [
        "up alpha:001_a", "up alpha:002_b", "up alpha:003_c",
        "down alpha:002_b", "down alpha:001_a"]
    assert _history(root) == []
    assert OLD_VERSION in _options(root).values()
