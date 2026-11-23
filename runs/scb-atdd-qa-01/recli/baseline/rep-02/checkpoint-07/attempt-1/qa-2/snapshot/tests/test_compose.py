import os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(args, d):
    env = dict(os.environ, APPCTL_ROOT_DIR=os.path.join(d, "root"))
    return subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")]
                          + args, capture_output=True, text=True, env=env,
                          cwd=d)


class Compose(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        with open(os.path.join(self.d, "docker-compose.yml"), "w") as fh:
            fh.write("services:\n  web: {image: a}\n  db: {image: b}\n"
                     "  app: {image: c}\n")

    def test_services_order(self):
        p = run(["site", "config", "--services"], self.d)
        self.assertEqual(p.stdout, "web\ndb\napp\n", p.stderr)

    def test_custom_override(self):
        with open(os.path.join(self.d, "x.yml"), "w") as fh:
            fh.write("services:\n  cache: {image: r}\n  web: {ports: []}\n")
        with open(os.path.join(self.d, "appctl.yml"), "w") as fh:
            fh.write("custom-compose: x.yml\n")
        p = run(["site", "config", "--services"], self.d)
        self.assertEqual(p.stdout, "web\ndb\napp\ncache\n")

    def test_missing_override(self):
        with open(os.path.join(self.d, "appctl.yml"), "w") as fh:
            fh.write("custom-compose: nope.yml\n")
        p = run(["site", "config", "--services"], self.d)
        self.assertEqual(p.stderr, "Warning: File: %s does not exist. "
                         % os.path.realpath(os.path.join(self.d, "nope.yml")) +
                         "Falling back to default compose file.\n")
        self.assertEqual(p.stdout, "web\ndb\napp\n")


if __name__ == "__main__":
    unittest.main()
