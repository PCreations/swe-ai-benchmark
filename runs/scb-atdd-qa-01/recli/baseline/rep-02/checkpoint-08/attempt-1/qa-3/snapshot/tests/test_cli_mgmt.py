import json, os, sqlite3, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DOCKER = """#!/bin/sh
echo "docker $*" >> "$DLOG"
[ "${DPS:-0}" != 0 ] && exit $DPS
case "$1" in
  ps) [ "$2" = "-aq" ] && echo c1; exit ${DPS:-0};;
  network|volume) [ "$2" = "ls" ] && echo "${1}1"; exit 0;;
  images) echo img1; exit 0;;
esac
exit 0
"""


class CliMgmt(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.bin = os.path.join(self.d, "bin")
        os.makedirs(self.bin)
        for name, body in (("docker", DOCKER),
                           ("docker-compose",
                            '#!/bin/sh\necho "${CVER:-2.20.0}"\n')):
            p = os.path.join(self.bin, name)
            with open(p, "w") as fh:
                fh.write(body)
            os.chmod(p, 0o755)
        self.root = os.path.join(self.d, "root")

    def run_(self, *args, inp=None, **env):
        e = dict(os.environ, APPCTL_ROOT_DIR=self.root, HOME=self.d,
                 DLOG=os.path.join(self.d, "dlog"),
                 APPCTL_RUNTIME_RETRY_DELAY="0",
                 PATH=self.bin + ":/usr/bin:/bin")
        e.pop("APPCTL_RUNTIME_ALIAS", None)
        e.update(env)
        p = subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")]
                           + list(args), capture_output=True, text=True,
                           env=e, cwd=self.d, input=inp)
        return p.returncode, p.stdout, p.stderr

    def set_version(self, v):
        c = sqlite3.connect(os.path.join(self.root, "db", "appctl.sqlite"))
        c.execute("UPDATE options SET value=? WHERE key='version'", (v,))
        c.commit()
        c.close()

    def test_first_run(self):
        rel = os.path.join(self.d, "rel.json")
        with open(rel, "w") as fh:
            fh.write("[]")
        c, o, _ = self.run_("cli", "check-update", APPCTL_RELEASES_URL=rel)
        self.assertEqual(c, 0)
        self.assertTrue(o.startswith("Success: AppCtl has been set up"))
        self.assertNotIn("set up", self.run_("cli", "check-update",
                                             APPCTL_RELEASES_URL=rel)[1])
        self.d2 = self.root
        self.root = os.path.join(self.d, "root2")
        c, o, e = self.run_("help", "site")
        self.assertTrue(o.startswith("NAME"))

    def test_first_run_machine_output(self):
        self.assertEqual(self.run_("cli", "version")[1], "appctl 1.0.0\n")

    def test_requirements(self):
        self.assertEqual(self.run_("site", "up", DPS="1")[0], 1)
        c, o, e = self.run_("site", "up", DPS="1")
        self.assertEqual(c, 1)
        self.assertIn("Container runtime is not running", e)
        log = open(os.path.join(self.d, "dlog")).read()
        self.assertGreaterEqual(log.count("docker ps\n"), 3 * 2)
        # In-process commands only run the non-halting probe.
        self.assertEqual(self.run_("site", "list", DPS="1")[0], 0)
        c, _, e = self.run_("site", "up", CVER="1.10.0")
        self.assertEqual(c, 1)
        self.assertIn("Compose tool version", e)
        self.assertEqual(self.run_("config", "list", DPS="1")[0], 0)
        self.assertEqual(self.run_("cli", "info", DPS="1")[0], 0)
        self.assertEqual(self.run_("site", "up", DPS="1",
                                   APPCTL_PLATFORM="darwin")[0], 1)
        self.assertIn("brew", self.run_("site", "up", DPS="1",
                                        APPCTL_PLATFORM="darwin")[2])

    def test_older_binary(self):
        self.run_("cli", "version")
        self.set_version("9.0.0")
        c, _, e = self.run_("site", "list")
        self.assertEqual(c, 1)
        self.assertIn("update", e)
        c, o, e = self.run_("cli", "version")
        self.assertEqual((c, o), (0, "appctl 1.0.0\n"))
        self.assertIn("Warning", e)
        self.assertEqual(self.run_("cli", "has-command", "site"),
                         (0, "", ""))

    def test_has_command(self):
        self.assertEqual(self.run_("cli", "has-command", "site create"),
                         (0, "", ""))
        self.assertEqual(self.run_("cli", "has-command", "site nope"),
                         (1, "", ""))

    def test_dumps(self):
        d = json.loads(self.run_("cli", "cmd-dump")[1])
        names = [c["name"] for c in d["subcommands"]]
        flat = {}

        def walk(n, prefix=""):
            for s in n["subcommands"]:
                full = (prefix + " " + s["name"]).strip()
                flat[full] = s
                walk(s, full)
        walk(d)
        self.assertIn("synopsis", flat["cli version"])
        self.assertEqual(names, sorted(names))
        leaf = d["subcommands"][0]["subcommands"][0]
        for key in ("name", "description", "longdesc", "subcommands",
                    "synopsis"):
            self.assertIn(key, leaf)
        p = json.loads(self.run_("cli", "param-dump", "--with-values")[1])
        self.assertEqual(list(p), sorted(p))
        self.assertIn("value", p["color"])
        self.assertEqual(json.loads(self.run_(
            "cli", "param-dump", "--with-values", "--no-color")[1])
            ["color"]["value"], False)
        self.assertTrue(self.run_("cli", "param-dump",
                                  "--format=var_export")[1].startswith("{"))
        self.assertEqual(list(d), sorted(d))
        self.assertEqual(self.run_("plugin", "list", DPS="1")[0], 0)

    def test_alias(self):
        env = {"APPCTL_RUNTIME_ALIAS": '{"@p": {"path": "/x"}}'}
        self.assertEqual(self.run_("cli", "alias", **env)[1],
                         self.run_("cli", "aliases", **env)[1])
        data = json.loads(self.run_("cli", "alias", "--format=json",
                                    **env)[1])
        self.assertEqual(data["@p"], {"path": "/x"})

    def test_completions(self):
        env = {"APPCTL_RUNTIME_ALIAS": '{"@p": {"path": "/x"}}'}
        o = self.run_("cli", "completions", "--line=appctl ", "--point=7",
                      **env)[1].splitlines()
        self.assertIn("@p ", o)
        self.assertIn("site ", o)
        self.assertEqual(o, sorted(o))
        o = self.run_("cli", "completions", "--line=appctl si", "--point=9",
                      "--shell=zsh")[1]
        self.assertEqual(o.split(":")[0], "site")
        o = self.run_("cli", "completions", "--line=appctl site xx",
                      "--point=12")[1]
        self.assertIn("create ", o.splitlines())

    def test_check_update(self):
        rel = os.path.join(self.d, "rel.json")
        with open(rel, "w") as fh:
            json.dump([{"tag_name": "v2.0.0", "assets": []},
                       {"tag_name": "v1.0.3", "assets": []},
                       {"tag_name": "v0.1.0", "assets": []}], fh)
        env = {"APPCTL_RELEASES_URL": rel}
        o = json.loads(self.run_("cli", "check-update", "--format=json",
                                 **env)[1])
        self.assertEqual([r["update_type"] for r in o], ["major", "patch"])
        o = self.run_("cli", "check-update", "--major", "--patch",
                      "--field=version", **env)[1]
        self.assertEqual(o, "1.0.3\n")
        o = self.run_("cli", "check-update", "--minor", **env)[1]
        self.assertIn("Success", o)
        self.assertIn("minor", o)

    def test_update_macos(self):
        c, _, e = self.run_("cli", "update", "--yes", APPCTL_PLATFORM="darwin")
        self.assertEqual((c, e), (1, "Error: Self-update is not available. "
                                     "Please use your system package manager "
                                     "to update.\n"))

    def test_self_uninstall(self):
        self.run_("cli", "version")
        c, _, _ = self.run_("cli", "self-uninstall", inp="n\n")
        self.assertEqual(c, 1)
        self.assertTrue(os.path.isdir(self.root))
        self.assertEqual(self.run_("cli", "self-uninstall", "--yes",
                                   DPS="1")[0], 1)
        c, o, e = self.run_("cli", "self-uninstall", "--yes")
        self.assertEqual(c, 0, e)
        self.assertFalse(os.path.exists(self.root))
        log = open(os.path.join(self.d, "dlog")).read()
        for cmd in ("rm -f c1", "network rm network1", "volume rm -f volume1",
                    "rmi -f img1"):
            self.assertIn(cmd, log)


if __name__ == "__main__":
    unittest.main()
