import os, signal, sqlite3, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(args, env, ignore_chld=False):
    e = dict(os.environ); e.update(env)
    pre = (lambda: signal.signal(signal.SIGCHLD, signal.SIG_IGN)) if ignore_chld else None
    return subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")] + args,
                          capture_output=True, text=True, env=e, preexec_fn=pre)


class QA1(unittest.TestCase):
    def setUp(self):
        self.env = {"APPCTL_ROOT_DIR": os.path.join(tempfile.mkdtemp(), "root")}

    def test_raw_insert_without_modified_on(self):
        self.assertEqual(run(["cli", "version"], self.env).returncode, 0)
        c = sqlite3.connect(os.path.join(self.env["APPCTL_ROOT_DIR"], "db", "appctl.sqlite"))
        c.execute("INSERT INTO options (key, value) VALUES (?, ?)", ("k", "v"))
        c.execute("INSERT INTO migrations (migration, type) VALUES (?, ?)", ("m", "db"))
        c.commit()
        row = c.execute("SELECT modified_on FROM options").fetchone()
        self.assertRegex(row[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_sigchld_ignored_warns(self):
        p = run(["--debug", "site", "list"], self.env, ignore_chld=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("return code: -1", p.stderr.lower())
        self.assertIn("Warning:", p.stderr)


if __name__ == "__main__":
    unittest.main()
