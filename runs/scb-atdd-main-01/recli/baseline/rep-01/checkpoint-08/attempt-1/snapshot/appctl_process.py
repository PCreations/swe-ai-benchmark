"""Process execution, file cache and archive extraction for appctl."""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

import appctl_config
import appctl_output as out

OBFUSCATED = "******"
SIGCHLD_WARNING = ("Spawned process returned exit code -1, which could be caused by a custom "
                   "signal handling configuration (e.g. SIGCHLD being ignored or handled "
                   "elsewhere).")


# ---------------------------------------------------------------------------
# External command execution
# ---------------------------------------------------------------------------

class ProcessRun:
    """Structured result of an external command execution."""

    def __init__(self, command, stdout, stderr, return_code, cwd, env, run_time):
        self.command = command
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code
        self.cwd = cwd
        self.env = env
        self.run_time = run_time

    @property
    def success(self):
        return self.return_code == 0

    def __repr__(self):
        return "ProcessRun(command=%r, return_code=%r, run_time=%.3f)" % (
            self.command, self.return_code, self.run_time)


def _command_text(command):
    if isinstance(command, (list, tuple)):
        return " ".join(shlex.quote(str(c)) for c in command)
    return str(command)


def obfuscate(text, obfuscate_list=None):
    text = str(text)
    for secret in obfuscate_list or ():
        if secret is None:
            continue
        secret = str(secret)
        if secret:
            text = text.replace(secret, OBFUSCATED)
    return text


def _log_command(command, obfuscate_list):
    out.debug("Running command: %s" % obfuscate(_command_text(command), obfuscate_list))


def run(command, cwd=None, env=None, obfuscate_list=None, stdin=None):
    """Run an external command; return a ProcessRun with outputs and timing."""
    obfuscate_list = list(obfuscate_list or [])
    _log_command(command, obfuscate_list)
    shell = not isinstance(command, (list, tuple))
    start = time.time()
    try:
        proc = subprocess.run(command, shell=shell, cwd=cwd, env=env,
                              input=stdin, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True)
        stdout, stderr, code = proc.stdout or "", proc.stderr or "", proc.returncode
    except OSError as e:
        stdout, stderr, code = "", str(e.strerror or e), 127
    run_time = time.time() - start
    if stdout:
        out.debug("STDOUT: %s" % obfuscate(stdout.rstrip("\n"), obfuscate_list))
    if stderr:
        out.debug("STDERR: %s" % obfuscate(stderr.rstrip("\n"), obfuscate_list))
    out.debug("Return code: %s" % code)
    if code == -1:
        out.warning(SIGCHLD_WARNING)
    return ProcessRun(command, stdout, stderr, code, cwd, env, run_time)


def run_success(command, cwd=None, env=None, obfuscate_list=None):
    """Run an external command, passing output through; return True on success."""
    obfuscate_list = list(obfuscate_list or [])
    _log_command(command, obfuscate_list)
    shell = not isinstance(command, (list, tuple))
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        code = subprocess.call(command, shell=shell, cwd=cwd, env=env)
    except OSError:
        code = 127
    out.debug("Return code: %s" % code)
    if code == -1:
        out.warning(SIGCHLD_WARNING)
    return code == 0


# ---------------------------------------------------------------------------
# Re-dispatching appctl commands in a child process
# ---------------------------------------------------------------------------

def self_argv(command, runtime=None):
    """Build argv for invoking appctl itself, preserving runtime flags."""
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "appctl.py")
    args = shlex.split(command) if isinstance(command, str) else list(command)
    flags = []
    for key, value in (runtime or {}).items():
        if value is None or value is False:
            continue
        if any(a == "--" + key or a.startswith("--%s=" % key) for a in args):
            continue
        values = value if isinstance(value, list) else [value]
        for v in values:
            if v is True:
                flags.append("--%s" % key)
            else:
                flags.append("--%s=%s" % (key, v))
    return [sys.executable, script] + args + flags


def run_appctl_command(command, runtime=None, launch=True, return_mode=False,
                       parse=None, exit_error=True, obfuscate_list=None):
    """Run an appctl command in a child process.

    return_mode: False (pass output through), True/'stdout', 'stderr',
    'return_code' or 'all' (ProcessRun). parse='json' decodes stdout.
    """
    env = dict(os.environ)
    cfg_path = appctl_config.global_config_path()
    if cfg_path:
        env["APPCTL_CONFIG_PATH"] = cfg_path
    argv = self_argv(command, runtime)
    if not return_mode:
        ok = run_success(argv, env=env, obfuscate_list=obfuscate_list)
        if not ok and exit_error:
            return 1
        return 0 if ok else 1
    result = run(argv, env=env, obfuscate_list=obfuscate_list)
    if return_mode == "all":
        return result
    if return_mode == "return_code":
        return result.return_code
    if return_mode == "stderr":
        return result.stderr.strip()
    value = result.stdout.strip()
    if parse == "json":
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


# ---------------------------------------------------------------------------
# File cache
# ---------------------------------------------------------------------------

CACHE_TTL = 15552000           # 180 days, in seconds
CACHE_MAX_SIZE = 314572800     # 300 MiB


def cache_dir():
    env = os.environ.get("APPCTL_CACHE_DIR")
    if env:
        return env
    return os.path.join(appctl_config.root_dir(), ".cache")


class FileCache:
    def __init__(self, root=None, ttl=CACHE_TTL, max_size=CACHE_MAX_SIZE):
        self.root = root or cache_dir()
        self.ttl = int(ttl)
        self.max_size = int(max_size)
        self.enabled = self._ensure_dir(self.root)

    @staticmethod
    def _ensure_dir(path):
        if os.path.isdir(path):
            return True
        try:
            os.makedirs(path, exist_ok=True)
            return True
        except OSError as e:
            out.warning("Failed to create directory '%s': %s." % (path, e.strerror or e))
            return False

    # -- keys -------------------------------------------------------------
    @staticmethod
    def sanitize_key(key):
        key = str(key)
        parts = []
        for part in re.split(r"[\\/]+", key):
            clean = re.sub(r"[^A-Za-z0-9._-]", "-", part).strip(".")
            if clean:
                parts.append(clean[:100])
        safe = "/".join(parts)
        if not safe:
            safe = "key"
        # A short digest of the original key keeps distinct keys distinct even
        # when they sanitize to the same visible text.
        if safe != key:
            digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
            safe = "%s-%s" % (safe, digest)
        return safe

    def filename(self, key):
        return os.path.join(self.root, self.sanitize_key(key))

    # -- operations -------------------------------------------------------
    def has(self, key, ttl=None):
        if not self.enabled:
            return False
        path = self.filename(key)
        if not os.path.isfile(path):
            return False
        ttl = self.ttl if ttl is None else int(ttl)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return False
        if ttl > 0 and mtime + ttl < time.time():
            try:
                os.unlink(path)
            except OSError:
                pass
            return False
        return path

    def read(self, key, ttl=None):
        path = self.has(key, ttl)
        if not path:
            return False
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            return False
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data

    def write(self, key, contents):
        if not self.enabled:
            return False
        path = self.filename(key)
        d = os.path.dirname(path)
        if not self._ensure_dir(d):
            return False
        if isinstance(contents, str):
            contents = contents.encode("utf-8")
        try:
            with open(path, "wb") as fh:
                fh.write(contents)
            now = time.time()
            os.utime(path, (now, now))
        except OSError:
            return False
        return path

    def import_file(self, key, source):
        if not self.enabled or not os.path.isfile(source):
            return False
        path = self.filename(key)
        if not self._ensure_dir(os.path.dirname(path)):
            return False
        try:
            shutil.copyfile(source, path)
            now = time.time()
            os.utime(path, (now, now))
        except OSError:
            return False
        return path

    def export_file(self, key, target, ttl=None):
        path = self.has(key, ttl)
        if not path:
            return False
        try:
            shutil.copyfile(path, target)
        except OSError:
            return False
        return target

    def remove(self, key):
        if not self.enabled:
            return False
        path = self.filename(key)
        if os.path.isfile(path):
            try:
                os.unlink(path)
                return True
            except OSError:
                return False
        return False

    def _entries(self):
        entries = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames.sort()
            for name in sorted(filenames):
                path = os.path.join(dirpath, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                entries.append((st.st_mtime, os.path.relpath(path, self.root), st.st_size, path))
        return entries

    def clean(self):
        """Remove expired entries, then evict oldest entries until under max size."""
        if not self.enabled:
            return False
        now = time.time()
        remaining = []
        for mtime, rel, size, path in self._entries():
            if self.ttl > 0 and mtime + self.ttl < now:
                try:
                    os.unlink(path)
                except OSError:
                    remaining.append((mtime, rel, size, path))
            else:
                remaining.append((mtime, rel, size, path))
        total = sum(e[2] for e in remaining)
        if self.max_size > 0 and total > self.max_size:
            # Least recently used first; ties broken by relative path.
            for mtime, rel, size, path in sorted(remaining, key=lambda e: (e[0], e[1])):
                if total <= self.max_size:
                    break
                try:
                    os.unlink(path)
                    total -= size
                except OSError:
                    pass
        return True

    def clear(self):
        if not self.enabled:
            return False
        for _, _, _, path in self._entries():
            try:
                os.unlink(path)
            except OSError:
                pass
        return True

    def prune(self):
        """Remove all but the newest file for each base name (versioned downloads)."""
        if not self.enabled:
            return False
        groups = {}
        for mtime, rel, size, path in self._entries():
            base = re.sub(r"-[0-9][^/]*$", "", rel)
            groups.setdefault(base, []).append((mtime, rel, path))
        for base, items in groups.items():
            items.sort(key=lambda e: (e[0], e[1]))
            for _, _, path in items[:-1]:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        return True


_CACHE = {}


def get_cache():
    key = cache_dir()
    if key not in _CACHE:
        _CACHE[key] = FileCache(key)
    return _CACHE[key]


# ---------------------------------------------------------------------------
# Archive extraction
# ---------------------------------------------------------------------------

class ExtractionError(Exception):
    pass


UNSUPPORTED_MSG = "Extraction only supported for '.zip' and '.tar.gz' file types."


def archive_type(path):
    lower = str(path).lower()
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith(".tar.gz"):
        return "tar.gz"
    return None


def _zip_module():
    try:
        import zipfile
        return zipfile
    except ImportError:  # pragma: no cover
        return None


def _safe_member(base, name):
    target = os.path.realpath(os.path.join(base, name))
    base_real = os.path.realpath(base)
    return target == base_real or target.startswith(base_real + os.sep)


def _extract_zip(archive, tempdir):
    zipfile = _zip_module()
    if zipfile is None:
        raise ExtractionError("Extracting a zip file requires zip archive support.")
    try:
        with zipfile.ZipFile(archive) as zf:
            for member in zf.infolist():
                if not _safe_member(tempdir, member.filename):
                    raise ExtractionError("Unsafe path in archive: '%s'." % member.filename)
            zf.extractall(tempdir)
    except (zipfile.BadZipFile, OSError) as e:
        raise ExtractionError("Failed to extract archive '%s': %s." % (archive, e))


def _extract_tarball(archive, tempdir):
    try:
        with tarfile.open(archive, "r:gz") as tf:
            members = []
            for m in tf.getmembers():
                if not _safe_member(tempdir, m.name):
                    raise ExtractionError("Unsafe path in archive: '%s'." % m.name)
                if m.issym() or m.islnk() or m.isdev():
                    continue
                members.append(m)
            tf.extractall(tempdir, members=members)
        return
    except ExtractionError:
        raise
    except (tarfile.TarError, OSError, EOFError) as e:
        out.warning("Failed to extract tarball with tarfile, falling back to 'tar xz' (%s)." % e)
    # Retry with the system tar binary in a fresh directory.
    for name in os.listdir(tempdir):
        p = os.path.join(tempdir, name)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p, ignore_errors=True)
        else:
            try:
                os.unlink(p)
            except OSError:
                pass
    if not shutil.which("tar"):
        raise ExtractionError("Failed to extract archive '%s'." % archive)
    result = run(["tar", "xz", "-f", os.path.abspath(archive), "-C", tempdir])
    if result.return_code != 0:
        msg = result.stderr.strip() or "tar returned exit code %d" % result.return_code
        raise ExtractionError("Failed to extract archive '%s': %s." % (archive, msg))


def _copy_overwrite(source, dest):
    """Copy files from source into dest, warning on non-writable targets."""
    failed = []
    os.makedirs(dest, exist_ok=True)
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, source)
        target_dir = dest if rel_dir == "." else os.path.join(dest, rel_dir)
        if not os.path.isdir(target_dir):
            try:
                os.makedirs(target_dir, exist_ok=True)
            except OSError:
                pass
        for name in sorted(filenames):
            src = os.path.join(dirpath, name)
            rel = name if rel_dir == "." else os.path.join(rel_dir, name)
            dst = os.path.join(dest, rel)
            ok = True
            if os.path.exists(dst) and not os.access(dst, os.W_OK):
                ok = False
            else:
                try:
                    shutil.copyfile(src, dst)
                    try:
                        shutil.copymode(src, dst)
                    except OSError:
                        pass
                except OSError:
                    ok = False
            if not ok:
                out.warning("Unable to copy '%s' to current directory." % rel)
                failed.append(rel)
    return failed


def extract(archive, dest):
    """Extract a .zip or .tar.gz archive into dest."""
    kind = archive_type(archive)
    if kind is None:
        raise ExtractionError(UNSUPPORTED_MSG)
    if not os.path.isfile(archive):
        raise ExtractionError("Cannot find archive '%s'." % archive)
    tempdir = tempfile.mkdtemp(prefix="appctl-extract-")
    try:
        if kind == "zip":
            _extract_zip(archive, tempdir)
        else:
            _extract_tarball(archive, tempdir)
        failed = _copy_overwrite(tempdir, dest)
    finally:
        shutil.rmtree(tempdir, ignore_errors=True)
    if failed:
        raise ExtractionError("There was an error overwriting existing files.")
    return True
