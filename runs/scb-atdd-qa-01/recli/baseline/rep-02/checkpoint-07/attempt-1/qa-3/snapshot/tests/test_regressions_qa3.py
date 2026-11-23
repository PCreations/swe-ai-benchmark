import os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(args, d):
    env = dict(os.environ)
    env.update(APPCTL_ROOT_DIR=os.path.join(d, "root"),
               PATH=os.path.join(d, "bin") + os.pathsep + env.get("PATH", ""))
    return subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")]
                          + args, capture_output=True, text=True, env=env)


def fake(name, body):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "bin"))
    f = os.path.join(d, "bin", name)
    with open(f, "w") as fh:
        fh.write(body)  # no shebang on purpose
    os.chmod(f, 0o755)
    return d


class QA3(unittest.TestCase):
    def test_shebangless_docker_minus_one_warns(self):
        p = run(["site", "list"], fake("docker", "echo fake\nkill -HUP $$\n"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("blog_id", p.stdout)
        self.assertIn("Warning", p.stderr)

    def test_shebangless_ssh_minus_one_warns(self):
        p = run(["--ssh=u@h", "site", "list"],
                fake("ssh", "echo remote\nkill -HUP $$\n"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("remote", p.stdout)
        self.assertIn("Warning", p.stderr)


if __name__ == "__main__":
    unittest.main()
