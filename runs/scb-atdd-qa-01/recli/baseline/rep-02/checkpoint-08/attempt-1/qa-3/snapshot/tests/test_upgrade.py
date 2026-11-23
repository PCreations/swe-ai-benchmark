import os, sqlite3, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import appctl  # noqa

FAKE = """#!/bin/sh
echo "%s $*" >> "$FAKE_LOG"
case "$1 $2" in
  "inspect -f") [ -n "$INSPECT" ] && { echo "$INSPECT"; exit 0; }; exit 1;;
  "pull appctl/global-db:"*) exit ${PULLFAIL:-0};;
  "version --short") [ -n "$CVER" ] && echo "$CVER"; exit 0;;
esac
case "$*" in
  *"up -d --no-deps"*) exit ${UPFAIL:-0};;
  *"up -d --remove-orphans"*) exit ${PUPFAIL:-0};;
esac
exit 0
"""


class Upgrade(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.bin = os.path.join(self.d, "bin")
        os.makedirs(self.bin)
        for name in ("docker", "docker-compose"):
            p = os.path.join(self.bin, name)
            with open(p, "w") as fh:
                fh.write(FAKE % name)
            os.chmod(p, 0o755)
        self.root = os.path.join(self.d, "root")
        self.pkgs = os.path.join(self.root, "packages")
        self.log = os.path.join(self.d, "log")
        os.makedirs(self.root)

    def run_cli(self, args=("cli", "version"), **env):
        e = dict(os.environ, APPCTL_ROOT_DIR=self.root, FAKE_LOG=self.log,
                 HOME=self.d, PATH=self.bin + ":/usr/bin:/bin")
        e.update(env)
        if os.path.exists(self.log):
            os.remove(self.log)
        p = subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")]
                           + list(args), capture_output=True, text=True,
                           env=e, cwd=self.d)
        calls = open(self.log).read() if os.path.exists(self.log) else ""
        return p, calls

    def sql(self, q, params=()):
        c = sqlite3.connect(os.path.join(self.root, "db", "appctl.sqlite"))
        try:
            r = c.execute(q, params).fetchall()
            c.commit()
            return r
        finally:
            c.close()

    def mig(self, ext, mtype, name, body):
        d = os.path.join(self.pkgs, ext, "migrations", mtype)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name + ".py"), "w") as fh:
            fh.write(body)

    def old_version(self):
        self.run_cli()
        self.sql("UPDATE options SET value='0.9.0' WHERE key='version'")

    def test_fresh_install_records_version(self):
        p, calls = self.run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, "appctl 1.0.0\n")
        self.assertEqual(self.sql("SELECT value FROM options WHERE "
                                  "key='version'"), [("1.0.0",)])
        self.assertNotIn("pull", calls)

    def test_migrations_order_identity_and_rollback(self):
        out = os.path.join(self.d, "trace")
        body = ("def up():\n    open(%r,'a').write('up %%s\\n' %% "
                "migration['id'])\n"
                "def down():\n    open(%r,'a').write('down %%s\\n' %% "
                "migration['id'])\n") % (out, out)
        self.mig("a", "db", "20200101000000_x", body)
        self.mig("b", "db", "20200101000000_x", body)
        self.mig("a", "db", "20190101000000_y", body)
        self.old_version()
        p, calls = self.run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(open(out).read().split("\n")[:3],
                         ["up 20190101000000_y@a", "up 20200101000000_x@a",
                          "up 20200101000000_x@b"])
        rows = self.sql("SELECT migration, type FROM migrations ORDER BY id")
        self.assertEqual(rows, [("20190101000000_y@a", "db"),
                                ("20200101000000_x@a", "db"),
                                ("20200101000000_x@b", "db")])
        self.assertTrue(all(r[0] for r in self.sql(
            "SELECT timestamp FROM migrations")))
        self.assertIn("docker pull appctl/global-db:v1.0.0", calls)
        self.assertIn("network prune", calls)
        self.assertEqual(self.sql("SELECT value FROM options WHERE key="
                                  "'appctl/global-db'"), [("v1.0.0",)])
        # failing batch
        os.remove(out)
        self.mig("c", "db", "20210101000000_a", body)
        self.mig("c", "db", "20210101000001_b", "def up():\n    raise "
                 "RuntimeError('boom')\n")
        self.sql("UPDATE options SET value='0.9.0' WHERE key='version'")
        p, _ = self.run_cli()
        self.assertEqual(p.returncode, 1)
        self.assertIn("Error: There was some error while migrating. Please "
                      "check logs.", p.stderr)
        self.assertEqual(open(out).read(), "up 20210101000000_a@c\n"
                         "down 20210101000000_a@c\n")
        self.assertEqual(len(self.sql("SELECT * FROM migrations")), 3)
        self.assertEqual(self.sql("SELECT value FROM options WHERE "
                                  "key='version'"), [("0.9.0",)])

    def test_container_migration_failure_rolls_back_db(self):
        self.old_version()
        self.mig("a", "db", "001_a", "def up(): pass\n")
        self.mig("a", "container", "001_c", "def up(): return False\n")
        p, calls = self.run_cli()
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.sql("SELECT * FROM migrations"), [])
        self.assertNotIn("pull", calls)

    def test_pull_failure(self):
        self.old_version()
        p, calls = self.run_cli(PULLFAIL="1")
        self.assertEqual(p.returncode, 1)
        self.assertIn("Error: Unable to pull appctl/global-db. Please check "
                      "logs for more details.", p.stderr)
        self.assertEqual(self.sql("SELECT value FROM options WHERE "
                                  "key='version'"), [("0.9.0",)])

    def test_global_upgrade_and_rollback(self):
        self.old_version()
        self.sql("INSERT INTO options (key, value, modified_on) VALUES "
                 "('appctl/global-cache', 'v1.0.0', 'x')")
        p, calls = self.run_cli(INSPECT="running", UPFAIL="1")
        self.assertEqual(p.returncode, 1)
        self.assertIn("docker rename appctl-global-proxy "
                      "appctl-global-proxy-appctl-backup", calls)
        self.assertIn("docker rename appctl-global-proxy-appctl-backup "
                      "appctl-global-proxy\ndocker start appctl-global-proxy",
                      calls)
        self.assertNotIn("stop appctl-global-cache", calls)
        self.assertFalse(os.path.exists(os.path.join(self.root, "global")))
        p, calls = self.run_cli(INSPECT="running")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("up -d --no-deps global-db", calls)
        self.assertNotIn("global-cache", calls.replace(
            "appctl/global-cache", ""))
        self.assertIn("rm -f appctl-global-db-appctl-backup", calls)

    def test_project_upgrade(self):
        proj = os.path.join(self.d, "proj")
        os.makedirs(proj)
        compose = os.path.join(proj, "docker-compose.yml")
        with open(compose, "w") as fh:
            fh.write("services:\n  web:\n    image: appctl/php:v0.1\n")
        other = os.path.join(self.d, "other")
        os.makedirs(other)
        with open(os.path.join(other, "docker-compose.yml"), "w") as fh:
            fh.write("services:\n  web:\n    image: nginx:1\n")
        self.old_version()
        self.sql("INSERT INTO sites (site_url, site_fs_path, created_on) "
                 "VALUES ('a.com', ?, 'x'), ('b.com', ?, 'x')",
                 (proj, other))
        p, calls = self.run_cli(PUPFAIL="1")
        self.assertEqual(p.returncode, 1)
        self.assertIn("image: appctl/php:v0.1", open(compose).read())
        p, calls = self.run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("image: appctl/php:v1.0.0", open(compose).read())
        self.assertIn("-p acom up -d", calls)
        self.assertNotIn("-p bcom", calls)

    def test_compose_upgrade_failure_preserves(self):
        self.old_version()
        before = open(os.path.join(self.bin, "docker-compose")).read()
        p, calls = self.run_cli(CVER="1.25.0",
                                APPCTL_COMPOSE_URL="/nonexistent")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Unable to upgrade the compose tool", p.stderr)
        self.assertEqual(open(os.path.join(self.bin, "docker-compose"))
                         .read(), before)
        self.assertEqual(sorted(os.listdir(self.bin)),
                         ["docker", "docker-compose"])

    def test_disk_space(self):
        self.old_version()
        self.mig("a", "db", "001_a", "def up(): pass\n")
        p, calls = self.run_cli(APPCTL_MIN_DISK_SPACE=str(10 ** 18))
        self.assertEqual(p.returncode, 1)
        self.assertIn("minimum 5GB disk space is required", p.stderr)
        self.assertNotIn("pull", calls)
        self.assertEqual(self.sql("SELECT * FROM migrations"), [])

    def test_fresh_install_runs_migrations_and_checks_disk(self):
        tool = os.path.join(self.root, "migrations", "db")
        os.makedirs(tool)
        with open(os.path.join(tool, "002_b.py"), "w") as fh:
            fh.write("def up(): pass\n")
        with open(os.path.join(tool, "001_a.py"), "w") as fh:
            fh.write("class AddThing:\n    def up(self): pass\n")
        p, calls = self.run_cli(APPCTL_MIN_DISK_SPACE=str(10 ** 18))
        self.assertEqual(p.returncode, 1)
        self.assertIn("minimum 5GB disk space is required", p.stderr)
        p, calls = self.run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.sql("SELECT migration FROM migrations ORDER BY "
                                  "id"), [("001_a",), ("002_b",)])
        self.assertNotIn("pull", calls)
        # same version, new pending migration, recorded one excluded
        with open(os.path.join(tool, "003_c.py"), "w") as fh:
            fh.write("def up(): pass\n")
        with open(os.path.join(tool, "004_d.py"), "w") as fh:
            fh.write("def up(): raise Exception('x')\n")
        self.sql("INSERT INTO migrations (migration, type, timestamp) VALUES "
                 "('004_d', 'db', '2020-01-01 00:00:00')")
        p, calls = self.run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.sql("SELECT * FROM migrations")), 4)
        # broken symlink
        os.symlink(os.path.join(self.d, "nope.py"),
                   os.path.join(tool, "005_e.py"))
        p, calls = self.run_cli()
        self.assertEqual(p.returncode, 1)
        self.assertIn(os.path.join(tool, "005_e.py"), p.stderr)

    def test_df_disk_space(self):
        df = os.path.join(self.bin, "df")
        with open(df, "w") as fh:
            fh.write("#!/bin/sh\necho 'Filesystem 1024-blocks Used "
                     "Available Capacity Mounted on'\necho \"/dev/x 9 9 "
                     "%s 1%% /\"\n" % "${DFAVAIL}")
        os.chmod(df, 0o755)
        self.old_version()
        p, _ = self.run_cli(DFAVAIL=str(5 * 1024 * 1024 - 1))
        self.assertEqual(p.returncode, 1)
        self.assertIn("minimum 5GB disk space is required", p.stderr)
        self.assertEqual(self.sql("SELECT value FROM options WHERE "
                                  "key='version'"), [("0.9.0",)])
        p, _ = self.run_cli(DFAVAIL=str(5 * 1024 * 1024))
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_help_triggers_upgrade(self):
        self.old_version()
        self.mig("vendor/acme/ext", "db", "20200101000000_a",
                 "def up(db):\n    db.execute('CREATE TABLE t (x)')\n")
        p, calls = self.run_cli(("help",))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("docker pull", calls)
        self.assertEqual(self.sql("SELECT migration FROM migrations"),
                         [("20200101000000_a@vendor/acme/ext",)])
        self.assertEqual(self.sql("SELECT value FROM options WHERE "
                                  "key='version'"), [("1.0.0",)])

    def test_root_img_versions_and_root_extensions(self):
        with open(os.path.join(self.root, "img-versions.json"), "w") as fh:
            fh.write('{"acme/a": "v2", "acme/b": "v3"}')
        for ext in ("ext-b", "ext-a"):
            d = os.path.join(self.root, ext, "migrations", "db")
            os.makedirs(d)
            with open(os.path.join(d, "001_same.py"), "w") as fh:
                fh.write("def up(db): pass\n")
        d = os.path.join(self.root, "migrations", "container")
        os.makedirs(d)
        with open(os.path.join(d, "002_script.py"), "w") as fh:
            fh.write("import sys\nassert sys.argv[1] == 'up'\n")
        p, calls = self.run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(
            [l for l in calls.splitlines() if " pull " in l],
            ["docker pull acme/a:v2", "docker pull acme/b:v3"])
        self.assertEqual(self.sql("SELECT migration, type FROM migrations "
                                  "ORDER BY id"),
                         [("001_same@ext-a", "db"), ("001_same@ext-b", "db"),
                          ("002_script", "container")])
        p, calls = self.run_cli(PULLFAIL="0")
        self.assertNotIn("pull", calls)

    def test_pull_failure_on_fresh_install(self):
        with open(os.path.join(self.root, "img-versions.json"), "w") as fh:
            fh.write('{"appctl/global-db": "v9"}')
        p, calls = self.run_cli(PULLFAIL="1")
        self.assertEqual(p.returncode, 1)
        self.assertIn("Unable to pull appctl/global-db. Please check logs "
                      "for more details.", p.stderr)

    def test_revertable_steps(self):
        log = []
        s = appctl.RevertableSteps()
        s.add_step("a", lambda: log.append("a"), lambda: log.append("-a"))
        s.add_step("b", lambda: log.append("b"))
        s.add_step("c", lambda: log.append("c"),
                   lambda: 1 / 0)
        s.add_step("d", lambda: False, lambda: log.append("-d"))
        self.assertFalse(s.execute())
        self.assertEqual(log, ["a", "b", "c", "-d", "-a"])


if __name__ == "__main__":
    unittest.main()
