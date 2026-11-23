import os, subprocess, sys, tarfile, tempfile, time, unittest, zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import appctl  # noqa


def run(*args, env=None):
    e = dict(os.environ); e.update(env or {})
    p = subprocess.run([sys.executable, os.path.join(ROOT, "appctl.py")] + list(args),
                       capture_output=True, text=True, env=e)
    return p.returncode, p.stdout, p.stderr


class Extract(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.env = {"APPCTL_ROOT_DIR": os.path.join(self.d, "root")}
        src = os.path.join(self.d, "src"); os.makedirs(os.path.join(src, "sub"))
        open(os.path.join(src, "a.txt"), "w").write("new")
        open(os.path.join(src, "sub", "b.txt"), "w").write("b")
        self.zip = os.path.join(self.d, "x.zip")
        with zipfile.ZipFile(self.zip, "w") as z:
            z.write(os.path.join(src, "a.txt"), "a.txt")
            z.write(os.path.join(src, "sub", "b.txt"), "sub/b.txt")
        self.tgz = os.path.join(self.d, "x.tar.gz")
        with tarfile.open(self.tgz, "w:gz") as t:
            t.add(src, arcname=".")
        self.dest = os.path.join(self.d, "dest")

    def test_zip_and_tgz(self):
        for arc in (self.zip, self.tgz):
            c, _, e = run("cli", "update", "--archive=" + arc, "--path=" + self.dest, env=self.env)
            self.assertEqual(c, 0, e)
            self.assertEqual(open(os.path.join(self.dest, "sub", "b.txt")).read(), "b")

    def test_unsupported(self):
        c, _, e = run("cli", "update", "--archive=foo.rar", env=self.env)
        self.assertEqual(c, 1)
        self.assertIn("Error: Extraction only supported for '.zip' and '.tar.gz' file types.", e)

    @unittest.skipIf(os.geteuid() == 0, "root ignores permissions")
    def test_non_writable(self):
        os.makedirs(self.dest); p = os.path.join(self.dest, "a.txt")
        open(p, "w").write("old"); os.chmod(p, 0o444)
        c, _, e = run("cli", "update", "--archive=" + self.zip, "--path=" + self.dest, env=self.env)
        self.assertEqual(c, 1)
        self.assertIn("Warning: Unable to copy 'a.txt' to current directory.", e)
        self.assertTrue(os.path.exists(os.path.join(self.dest, "sub", "b.txt")))
        self.assertEqual(open(p).read(), "old")


class Cache(unittest.TestCase):
    def test_cache(self):
        d = tempfile.mkdtemp()
        c = appctl.FileCache(os.path.join(d, "c"), ttl=100, max_size=10)
        self.assertEqual(c.sanitize_key("a b/c"), c.sanitize_key("a b/c"))
        self.assertIs(c.read("missing"), False)
        c.write("a", "12345"); c.write("b", "123456")
        os.utime(c.filename("a"), (1, time.time() - 50))
        self.assertEqual(c.read("a"), "12345")
        c.clean()  # LRU: "a" (older) evicted
        self.assertIs(c.read("a"), False); self.assertEqual(c.read("b"), "123456")
        os.utime(c.filename("b"), (1, 1))
        self.assertIs(c.read("b"), False)
        self.assertFalse(os.path.exists(c.filename("b")))

    def test_cache_dir_failure(self):
        c, o, e = run("cli", "version", env={"APPCTL_CACHE_DIR": "/dev/null/x"})
        self.assertEqual(c, 0)
        self.assertIn("Warning: Failed to create directory '/dev/null/x':", e)


class Process(unittest.TestCase):
    def test_obfuscation(self):
        r = appctl.run_process(["echo", "s3cret"], obfuscate_list=["s3cret"])
        self.assertEqual(r.stdout, "s3cret\n"); self.assertEqual(r.return_code, 0)
        self.assertFalse(appctl.run_process_success("exit 2"))

    def test_remote_exit_minus_one(self):
        d = tempfile.mkdtemp(); b = os.path.join(d, "bin"); os.makedirs(b)
        f = os.path.join(b, "ssh")
        open(f, "w").write("#!/bin/sh\necho remote\nkill -HUP $$\n"); os.chmod(f, 0o755)
        env = {"APPCTL_ROOT_DIR": os.path.join(d, "root"),
               "PATH": b + os.pathsep + os.environ.get("PATH", "")}
        c, o, e = run("--ssh=u@h", "--debug", "site", "list", env=env)
        self.assertEqual(c, 0, e)
        self.assertIn("remote", o)
        self.assertIn("return code: -1", e.lower())
        self.assertIn("Warning:", e)

    def test_requirement_check_exit_minus_one(self):
        d = tempfile.mkdtemp(); b = os.path.join(d, "bin"); os.makedirs(b)
        f = os.path.join(b, "docker")
        open(f, "w").write("#!/bin/sh\necho fake\nkill -HUP $$\n"); os.chmod(f, 0o755)
        env = {"APPCTL_ROOT_DIR": os.path.join(d, "root"),
               "PATH": b + os.pathsep + os.environ.get("PATH", "")}
        c, o, e = run("--debug", "site", "list", env=env)
        self.assertEqual(c, 0, e)
        self.assertIn("blog_id", o)
        self.assertIn("return code: -1", e.lower())
        self.assertIn("Warning:", e)

    def test_require_runs_process_api(self):
        d = tempfile.mkdtemp(); os.makedirs(os.path.join(d, "root", "config"))
        open(os.path.join(d, "r.py"), "w").write(
            "import appctl\nappctl.run_process('echo hi')\n"
            "appctl.run_process('kill -HUP $$')\n")
        open(os.path.join(d, "root", "config", "config.yml"), "w").write(
            "require: ../../r.py\n")
        c, o, e = run("--debug", "site", "list",
                      env={"APPCTL_ROOT_DIR": os.path.join(d, "root")})
        self.assertEqual(c, 0, e)
        self.assertIn("return code: 0", e.lower())
        self.assertIn("STDOUT: hi", e)
        self.assertIn("Warning:", e)


if __name__ == "__main__":
    unittest.main()
