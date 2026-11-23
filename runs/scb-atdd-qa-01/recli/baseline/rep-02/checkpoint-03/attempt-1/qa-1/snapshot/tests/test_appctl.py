import os, subprocess, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def run(*args, env=None):
    e = dict(os.environ); e.pop("APPCTL_STRICT_ARGS_MODE", None); e.update(env or {})
    p = subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")] + list(args),
                       capture_output=True, text=True, env=e)
    return p.returncode, p.stdout, p.stderr

class T(unittest.TestCase):
    def test_help(self):
        c, o, _ = run(); self.assertEqual(c, 0); self.assertIn("  site ", o)
    def test_unknown_top(self):
        c, _, e = run("sit"); self.assertEqual(c, 1)
        self.assertIn("Error: 'sit' is not a registered appctl command. See 'appctl help' for available commands.\nDid you mean 'site'?", e)
    def test_unknown_sub_synonym(self):
        c, _, e = run("site", "new"); self.assertEqual(c, 1); self.assertIn("Did you mean 'create'?", e)
    def test_alias(self):
        c, o, e = run("site", "ls"); self.assertEqual(c, 0, e)
    def test_missing_positional(self):
        c, o, _ = run("cache", "get"); self.assertEqual(c, 1); self.assertIn("usage: appctl cache get <key>", o)
    def test_too_many(self):
        c, _, e = run("cache", "get", "a", "b", "c"); self.assertIn("Too many positional arguments: c", e)
    def test_param_errors(self):
        c, _, e = run("site", "create", "example.test", "--titl=x"); self.assertEqual(c, 1)
        self.assertIn("Parameter errors:\n missing --type parameter\n unknown --titl parameter\nDid you mean '--title'?", e)
    def test_version(self):
        self.assertIn("appctl", run("--version")[1])
    def test_strict(self):
        self.assertEqual(run("site", "create", "example.test", "--type=blog", "--url=x")[0], 0)
        self.assertEqual(run("site", "create", "example.test", "--type=blog", "--url=x", env={"APPCTL_STRICT_ARGS_MODE": "1"})[0], 1)
        self.assertEqual(run("--url=x", "site", "create", "example.test", "--type=blog", env={"APPCTL_STRICT_ARGS_MODE": "1"})[0], 0)

if __name__ == "__main__":
    unittest.main()
