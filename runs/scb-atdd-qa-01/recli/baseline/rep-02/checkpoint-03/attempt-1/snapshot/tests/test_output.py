import json, os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, "root")
        self.env = dict(os.environ, APPCTL_ROOT_DIR=self.root)
        for k in ("APPCTL_RUNTIME_ALIAS", "APPCTL_CONFIG_PATH", "APPCTL_STRICT_ARGS_MODE"):
            self.env.pop(k, None)

    def run_(self, *args, input=""):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")] + list(args),
                           capture_output=True, text=True, env=self.env, cwd=self.tmp, input=input)
        return p.returncode, p.stdout, p.stderr

    def log(self):
        path = os.path.join(self.root, "logs", "appctl.log")
        return open(path).read() if os.path.exists(path) else ""

    def test_formats(self):
        self.assertEqual(self.run_("plugin", "list", "--format=count")[1], "3\n")
        self.assertEqual(self.run_("user", "list", "--format=ids")[1], "1 2 3\n")
        data = json.loads(self.run_("user", "list", "--format=json", "--fields=LOGIN,id")[1])
        self.assertEqual(list(data[0]), ["user_login", "ID"])
        self.assertIn('"[""administrator""]"', self.run_("user", "list", "--format=csv")[1])
        self.assertIn("| Field", self.run_("post", "get", "1")[1])
        self.assertEqual(self.run_("post", "get", "1", "--field=title")[1], "Hello world!\n")

    def test_invalid_field(self):
        c, _, e = self.run_("plugin", "list", "--fields=name,nope")
        self.assertEqual((c, e), (1, "Error: Invalid field: nope.\n"))

    def test_color(self):
        self.assertIn("\033[", self.run_("cache", "flush", "--color")[1])
        self.assertTrue(self.run_("cache", "flush", "--no-color")[1].startswith("Success: "))
        self.assertTrue(self.run_("cache", "flush")[1].startswith("Success: "))

    def test_quiet_and_log(self):
        self.assertEqual(self.run_("cache", "flush", "--quiet")[1], "")
        self.run_("cache", "flush")
        self.assertNotIn("Success", self.log())
        self.assertGreaterEqual(self.log().count("=" * 72), 2)

    def test_confirm(self):
        c, o, e = self.run_("db", "drop", input=" no \n")
        self.assertEqual(c, 0)
        self.assertIn("[y/n]", o)
        self.assertIn("Warning: Operation cancelled.", e)
        self.assertIn("Success", self.run_("db", "drop", input=" Y \n")[1])
        self.assertIn("Success", self.run_("db", "drop", "--yes")[1])

    def test_stdin_json(self):
        c, _, e = self.run_("option", "update", "foo", "--format=json", input="{bad secret")
        self.assertEqual((c, e), (1, "Error: Invalid JSON: {bad secret\n"))
        self.assertNotIn("bad secret", self.log())
        c, o, _ = self.run_("option", "update", "foo", "--format=json", input='{"a": 1}')
        self.assertIn('"args": ["foo", {"a": 1}]', o)

    def test_sensitive(self):
        c, _, e = self.run_("user", "create", "bob", "bob@x.com", "--user_pass=hunter2")
        self.assertEqual(c, 1)
        self.assertIn("hunter2", e)
        self.run_("user", "create", "bob", "bob@x.com", "--user_pass=hunter2hunter2")
        self.assertNotIn("hunter2", self.log())

    def test_debug_group(self):
        _, _, e = self.run_("cache", "flush", "--debug=commands")
        self.assertIn("Debug (commands): Running command", e)
        self.assertNotIn("Using global config", e)

    def test_completion_not_logged(self):
        self.assertIn("cache", self.run_("cli", "completions", "--line=appctl ca")[1])
        self.assertEqual(self.log(), "")


if __name__ == "__main__":
    unittest.main()
