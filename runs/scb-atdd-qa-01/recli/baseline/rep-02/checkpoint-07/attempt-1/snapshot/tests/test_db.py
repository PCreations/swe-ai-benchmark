import os, re, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import appctl  # noqa


def run(*args, env=None):
    e = dict(os.environ); e.update(env or {})
    p = subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")] + list(args),
                       capture_output=True, text=True, env=e)
    return p.returncode, p.stdout, p.stderr


class DB(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.old = os.environ.get("APPCTL_ROOT_DIR")
        os.environ["APPCTL_ROOT_DIR"] = self.d

    def tearDown(self):
        appctl.db_close()
        if self.old is None:
            os.environ.pop("APPCTL_ROOT_DIR", None)
        else:
            os.environ["APPCTL_ROOT_DIR"] = self.old

    def test_created_on_run(self):
        c, _, e = run("cli", "version", env={"APPCTL_ROOT_DIR": self.d})
        self.assertEqual(c, 0, e)
        self.assertTrue(os.path.isfile(os.path.join(self.d, "db", "appctl.sqlite")))

    def test_options(self):
        self.assertIs(appctl.get_option("missing"), False)
        appctl.set_option("k", 1)
        self.assertEqual(appctl.get_option("k"), "1")
        appctl.set_option("k", "a'; DROP TABLE options; --")
        self.assertEqual(appctl.get_option("k"), "a'; DROP TABLE options; --")
        appctl.db_close()
        self.assertEqual(appctl.get_option("k"), "a'; DROP TABLE options; --")

    def test_migrations(self):
        calls = []
        migs = {"002": {"up": lambda: calls.append(2)},
                "001": {"up": lambda: calls.append(1)}}
        self.assertEqual(appctl.run_migrations(migs, "db"), ["001", "002"])
        self.assertEqual(appctl.run_migrations(migs, "db"), [])
        self.assertEqual(calls, [1, 2])
        rows = appctl.get_migrations()
        self.assertEqual([r["migration"] for r in rows], ["001", "002"])
        self.assertTrue(re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", rows[0]["modified_on"]))
        appctl.rollback_migration("002", migs["002"], "db")
        self.assertFalse(appctl.migration_exists("002", "db"))

    def test_connection_error(self):
        os.makedirs(os.path.join(self.d, "db", "appctl.sqlite"))
        c, _, e = run("cli", "version", env={"APPCTL_ROOT_DIR": self.d})
        self.assertEqual(c, 1)
        self.assertIn("Error: Unable to initialize connection to appctl sqlite database: ", e)

    def test_table_error(self):
        os.makedirs(os.path.join(self.d, "db"))
        with open(os.path.join(self.d, "db", "appctl.sqlite"), "w") as fh:
            fh.write("not a database" * 20)
        c, _, e = run("cli", "version", env={"APPCTL_ROOT_DIR": self.d})
        self.assertEqual(c, 1)
        self.assertIn("Error: Encountered Error while creating table: ", e)


if __name__ == "__main__":
    unittest.main()
