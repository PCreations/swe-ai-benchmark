import os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAKE = """#!/bin/sh
echo "%s $*" >> "$FAKE_LOG"
case "$1 $2" in
  "inspect -f") [ -n "$INSPECT" ] && { echo "$INSPECT"; exit 0; }; exit 1;;
  "ps -a") [ -n "$PSA" ] && echo "$PSA"; exit 0;;
  "network connect") exit ${NCFAIL:-0};;
  "network disconnect") exit ${NDFAIL:-0};;
  "volume inspect") exit ${VOLEX:-1};;
  "network inspect") exit 1;;
esac
exit 0
"""


class Containers(unittest.TestCase):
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
        self.services = os.path.join(self.root, "services")
        os.makedirs(self.services)
        with open(os.path.join(self.services, "docker-compose.yml"), "w") as fh:
            fh.write("services:\n  web: {image: a}\n  db: {image: b}\n")
        with open(os.path.join(self.services, "notes.txt"), "w") as fh:
            fh.write("not compose\n")
        self.log = os.path.join(self.d, "log")
        self.cwd = os.path.join(self.d, "cwd")
        os.makedirs(self.cwd)

    def run_cli(self, args, path=True, **env):
        e = dict(os.environ, APPCTL_ROOT_DIR=self.root, FAKE_LOG=self.log,
                 HOME=self.d,
                 PATH=(self.bin + ":" if path else "") + "/usr/bin:/bin")
        e.update(env)
        if os.path.exists(self.log):
            os.remove(self.log)
        p = subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")]
                           + args, capture_output=True, text=True, env=e,
                           cwd=self.cwd)
        calls = open(self.log).read() if os.path.exists(self.log) else ""
        return p, calls

    def test_create(self):
        p, calls = self.run_cli(["site", "create", "a.b.com", "--type=x",
                                 "--skip-tty"], INSPECT="false")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("docker network create --label", calls)
        self.assertIn("docker volume create --label", calls)
        self.assertIn("docker start appctl-global-proxy", calls)
        self.assertIn("abcom", calls)
        base = os.path.join(self.services, "docker-compose.yml")
        self.assertIn("docker-compose -f %s -p abcom up -d" % base, calls)
        self.assertIn(" exec -T web", calls)
        self.assertNotIn("notes.txt", calls)

    def test_custom_and_missing(self):
        custom = os.path.join(self.services, "x.yml")
        with open(custom, "w") as fh:
            fh.write("services:\n  cache: {image: r}\n")
        _, calls = self.run_cli(["site", "create", "a.com", "--type=x",
                                 "--custom-compose=" + custom])
        base = os.path.join(self.services, "docker-compose.yml")
        self.assertIn("-f %s -f %s" % (base, custom), calls)
        missing = os.path.join(self.services, "missing.yml")
        p, calls = self.run_cli(["site", "create", "a.com", "--type=x",
                                 "--custom-compose=" + missing])
        self.assertIn("Warning: File: %s does not exist. Falling back to "
                      "default compose file." % missing, p.stderr)
        self.assertIn("docker-compose -f %s -p" % base, calls)

    def test_existing_volume_and_connect_failure(self):
        p, calls = self.run_cli(["site", "create", "a.com", "--type=x"],
                                VOLEX="0", NCFAIL="1")
        self.assertNotIn("volume create", calls)
        self.assertEqual(p.returncode, 1)
        self.assertIn("There was some error connecting to", p.stderr)

    def test_delete(self):
        p, calls = self.run_cli(["site", "delete", "a.com", "--yes"],
                                NDFAIL="1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Warning: Error in disconnecting from Docker network",
                      p.stderr)
        self.assertIn("down --volumes --remove-orphans", calls)

    def test_services(self):
        p, _ = self.run_cli(["site", "config", "--services"])
        self.assertEqual(p.stdout, "web\ndb\n")

    def test_lifecycle_commands(self):
        _, calls = self.run_cli(["site", "start", "t.e.com"], INSPECT="exited")
        self.assertIn("docker start tecom_web_1", calls)
        _, calls = self.run_cli(["site", "start", "t.e.com"],
                                INSPECT="running")
        self.assertNotIn("docker start", calls)
        _, calls = self.run_cli(["site", "start", "t.e.com"])
        self.assertIn("up -d", calls)
        _, calls = self.run_cli(["site", "stop", "t.e.com"])
        self.assertIn("docker stop tecom_web_1", calls)
        _, calls = self.run_cli(["site", "restart", "t.e.com"])
        self.assertIn("docker restart tecom_db_1", calls)
        _, calls = self.run_cli(["site", "up", "t.e.com", "--services=db"])
        self.assertIn("-p tecom up -d db", calls)
        self.assertIn("docker network create --label", calls)
        _, calls = self.run_cli(["site", "exec", "t.e.com", "ls",
                                 "--skip-tty=yes"])
        self.assertIn(" exec -T web ls", calls)
        _, calls = self.run_cli(["site", "exec", "t.e.com", "ls"])
        self.assertIn(" exec web ls", calls)
        _, calls = self.run_cli(["site", "config"])
        self.assertIn("docker-compose -f ", calls)

    def test_eval_api(self):
        p, calls = self.run_cli(["eval", "print(boot_container('w'))"],
                                INSPECT="exited")
        self.assertEqual(p.stdout, "True\n", p.stderr)
        self.assertIn("docker start w", calls)
        script = os.path.join(self.d, "s.py")
        with open(script, "w") as fh:
            fh.write("import appctl\nappctl.compose_exec('web', 'ls', "
                     "passthrough=False)\nprint(args)\n")
        p, calls = self.run_cli(["--skip-tty", "eval-file", script, "a"])
        self.assertEqual(p.stdout, "['a']\n", p.stderr)
        self.assertIn(" exec -T web ls", calls)

    def test_runtime_missing(self):
        p, _ = self.run_cli(["site", "list"], path=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("Error: Container runtime is not installed. Please "
                      "install the container runtime to run AppCtl.",
                      p.stderr)


if __name__ == "__main__":
    unittest.main()
