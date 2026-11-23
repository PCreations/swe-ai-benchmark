import os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, APPCTL_ROOT_DIR=os.path.join(self.tmp, "root"))
        self.env.pop("APPCTL_RUNTIME_ALIAS", None)
        self.env.pop("APPCTL_CONFIG_PATH", None)

    def run_(self, *args, cwd=None, env=None):
        e = dict(self.env, **(env or {}))
        p = subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")] + list(args),
                           capture_output=True, text=True, env=e, cwd=cwd or self.tmp)
        return p.returncode, p.stdout, p.stderr

    def write(self, name, text):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)
        return path

    def test_all_without_aliases(self):
        c, _, e = self.run_("@all", "site", "list")
        self.assertEqual((c, e), (1, "Error: Cannot use '@all' when no aliases are registered.\n"))

    def test_autocreate(self):
        self.run_("cli", "version")
        with open(os.path.join(self.tmp, "root", "config", "config.yml")) as fh:
            self.assertEqual(fh.read(), "locale: en_US\ninstaller_version: stable\n")

    def test_group_invalid(self):
        self.write("appctl.yml", '"@staging":\n  ssh: ssh://deploy@staging.example.com\n'
                   '"@deploy-all":\n  - "@staging"\n  - "@nonexistent"\n')
        c, _, e = self.run_("@deploy-all", "site", "list")
        self.assertEqual(c, 1)
        self.assertEqual(e, "Error: Group '@deploy-all' contains one or more invalid aliases: @nonexistent.\n")

    def test_unknown_alias_suggestion(self):
        self.write("appctl.yml", '"@staging":\n  path: x\n')
        c, _, e = self.run_("@stagin", "cache", "flush")
        self.assertEqual((c, e), (1, "Error: Alias '@stagin' not found.\nDid you mean '@staging'?\n"))

    def test_disabled_and_precedence(self):
        self.write("root/config/config.yml", "disabled_commands: [cache flush]\n")
        self.assertIn("'cache flush' command has been disabled", self.run_("cache", "flush")[2])
        self.write("sub/appctl.yml", "disabled_commands: []\n")
        self.assertEqual(self.run_("cache", "flush", cwd=os.path.join(self.tmp, "sub"))[0], 0)

    def test_all_order_and_runtime_alias(self):
        self.write("appctl.yml", '"@b":\n  path: x\n"@A":\n  path: y\n')
        c, o, _ = self.run_("@all", "cache", "flush", "--quiet",
                            env={"APPCTL_RUNTIME_ALIAS": '{"@c": {"path": "z"}}'})
        self.assertEqual((c, o), (0, "@A\n@b\n@c\n"))

    def test_deprecated(self):
        c, _, e = self.run_("--blog=x", "cache", "flush")
        self.assertEqual(c, 0)
        self.assertIn("Warning: The --blog global parameter is deprecated.", e)
        self.assertNotIn("--blog", self.run_("help")[1])


if __name__ == "__main__":
    unittest.main()
