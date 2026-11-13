"""Process execution, file cache and archive extraction helpers for appctl."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

OBFUSCATED = "******"


class ProcessRun:
    """Structured result of an external command execution."""

    def __init__(self, stdout, stderr, return_code, command, cwd, env, run_time):
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code
        self.command = command
        self.cwd = cwd
        self.env = env
        self.run_time = run_time

    def __repr__(self):
        return (f"ProcessRun(return_code={self.return_code!r}, "
                f"run_time={self.run_time:.3f})")


def obfuscate(text, secrets):
    text = str(text)
    for s in secrets or ():
        if s:
            text = text.replace(str(s), OBFUSCATED)
    return text


def _command_string(command):
    if isinstance(command, (list, tuple)):
        import shlex
        return " ".join(shlex.quote(str(c)) for c in command)
    return str(command)


def run_process(command, logger, obfuscate_list=None, cwd=None, env=None, input_data=None):
    """Execute *command* and return a ProcessRun with outputs and timing."""
    secrets = list(obfuscate_list or [])
    shell = not isinstance(command, (list, tuple))
    logger.debug_msg("Running command: " + obfuscate(_command_string(command), secrets), "exec")
    start = time.monotonic()
    try:
        proc = subprocess.run(command, shell=shell, cwd=cwd, env=env, input=input_data,
                              capture_output=True, text=True)
        stdout, stderr, rc = proc.stdout, proc.stderr, proc.returncode
    except OSError as e:
        stdout, stderr, rc = "", str(e), 127
    run_time = time.monotonic() - start
    if stdout:
        logger.debug_msg("STDOUT: " + obfuscate(stdout.rstrip("\n"), secrets), "exec")
    if stderr:
        logger.debug_msg("STDERR: " + obfuscate(stderr.rstrip("\n"), secrets), "exec")
    logger.debug_msg(f"RETURN CODE: {rc}", "exec")
    if rc == -1:
        logger.warning("Spawned process returned exit code -1, which could be caused by a "
                       "custom compiled version of the runtime that uses the "
                       "--enable-sigchild option.")
    return ProcessRun(stdout, stderr, rc, command, cwd, env, run_time)


def run_success(command, logger, obfuscate_list=None, cwd=None, env=None):
    """Execute *command*; return True when it exits with code 0."""
    return run_process(command, logger, obfuscate_list, cwd=cwd, env=env).return_code == 0


def run_self(args, logger, script, runtime_args=None, parse=None, obfuscate_list=None,
             config_path=None):
    """Re-dispatch an appctl command in a child process.

    Preserves config path (via APPCTL_CONFIG_PATH) and global runtime flags.
    With parse='json', stdout is decoded as JSON before being returned.
    """
    env = dict(os.environ)
    if config_path:
        env["APPCTL_CONFIG_PATH"] = config_path
    command = [sys.executable, script] + list(runtime_args or []) + list(args)
    result = run_process(command, logger, obfuscate_list, env=env)
    if parse == "json":
        try:
            result.stdout = json.loads(result.stdout) if result.stdout.strip() else None
        except ValueError:
            result.stdout = None
    return result


# --------------------------------------------------------------------------
# File cache
# --------------------------------------------------------------------------

CACHE_TTL = 15552000  # 6 months
CACHE_MAX_SIZE = 314572800  # 300 MiB


class FileCache:
    def __init__(self, directory, logger, ttl=CACHE_TTL, max_size=CACHE_MAX_SIZE):
        self.logger = logger
        self.ttl = ttl
        self.max_size = max_size
        self.root = os.path.abspath(directory)
        self.enabled = True
        if not os.path.isdir(self.root):
            try:
                os.makedirs(self.root, exist_ok=True)
            except OSError as e:
                logger.warning(f"Failed to create directory '{self.root}': "
                               f"{e.strerror or e}.")
                self.enabled = False

    @staticmethod
    def sanitize_key(key):
        key = str(key)
        parts = []
        for part in re.split(r"[\\/]+", key):
            part = re.sub(r"[^A-Za-z0-9._-]", "-", part).strip(".")
            if part:
                parts.append(part[:100])
        safe = "/".join(parts) or "_"
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
        head, tail = (safe.rsplit("/", 1) if "/" in safe else ("", safe))
        tail = f"{digest}-{tail}"
        return f"{head}/{tail}" if head else tail

    def filename(self, key):
        return os.path.join(self.root, *self.sanitize_key(key).split("/"))

    def has(self, key, ttl=None):
        if not self.enabled:
            return False
        path = self.filename(key)
        if not os.path.isfile(path):
            return False
        ttl = self.ttl if ttl is None else ttl
        if ttl > 0 and os.path.getmtime(path) + ttl < time.time():
            try:
                os.remove(path)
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
                return fh.read()
        except OSError:
            return False

    def write(self, key, contents):
        if not self.enabled:
            return False
        path = self.filename(key)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            data = contents.encode("utf-8") if isinstance(contents, str) else contents
            with open(path, "wb") as fh:
                fh.write(data)
            now = time.time()
            os.utime(path, (now, now))
        except OSError:
            return False
        return True

    def import_file(self, key, source):
        if not self.enabled or not os.path.isfile(source):
            return False
        with open(source, "rb") as fh:
            return self.write(key, fh.read())

    def remove(self, key):
        path = self.filename(key)
        if self.enabled and os.path.isfile(path):
            os.remove(path)
            return True
        return False

    def _entries(self):
        entries = []
        for dirpath, _dirs, files in os.walk(self.root):
            for f in files:
                p = os.path.join(dirpath, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                entries.append((st.st_mtime, os.path.relpath(p, self.root), p, st.st_size))
        return entries

    def clean(self):
        """Remove expired entries, then evict least-recently-used ones over size."""
        if not self.enabled:
            return
        now = time.time()
        remaining = []
        for mtime, rel, path, size in self._entries():
            if self.ttl > 0 and mtime + self.ttl < now:
                try:
                    os.remove(path)
                except OSError:
                    remaining.append((mtime, rel, path, size))
            else:
                remaining.append((mtime, rel, path, size))
        total = sum(e[3] for e in remaining)
        if total <= self.max_size:
            return
        remaining.sort(key=lambda e: (e[0], e[1]))  # oldest first, ties by name
        for mtime, rel, path, size in remaining:
            if total <= self.max_size:
                break
            try:
                os.remove(path)
                total -= size
            except OSError:
                pass


# --------------------------------------------------------------------------
# Archive extraction
# --------------------------------------------------------------------------

class ExtractionError(Exception):
    pass


def archive_type(path):
    lowered = path.lower()
    if lowered.endswith(".tar.gz"):
        return "tar.gz"
    if lowered.endswith(".zip"):
        return "zip"
    return None


def _safe_member(name):
    norm = os.path.normpath(name.replace("\\", "/"))
    return not (os.path.isabs(norm) or norm == ".." or norm.startswith(".." + os.sep))


def _extract_zip(archive, target):
    try:
        import zipfile
    except ImportError:
        raise ExtractionError("Extracting a zip file requires zip support to be available.")
    try:
        with zipfile.ZipFile(archive) as zf:
            for member in zf.infolist():
                if not _safe_member(member.filename):
                    raise ExtractionError(f"Unsafe path in archive: '{member.filename}'.")
            zf.extractall(target)
    except (zipfile.BadZipFile, OSError) as e:
        raise ExtractionError(f"Failed to extract zip archive '{archive}': {e}.")


def _extract_targz(archive, target, logger):
    import tarfile
    try:
        with tarfile.open(archive, "r:gz") as tf:
            members = []
            for m in tf.getmembers():
                if not _safe_member(m.name):
                    raise ExtractionError(f"Unsafe path in archive: '{m.name}'.")
                if m.isfile() or m.isdir():
                    members.append(m)
            try:
                tf.extractall(target, members=members, filter="data")
            except TypeError:
                tf.extractall(target, members=members)
        return
    except ExtractionError:
        raise
    except (tarfile.TarError, OSError, EOFError) as e:
        logger.warning(f"Failed to extract tar.gz archive '{archive}' natively "
                       f"({e}). Retrying with the system 'tar' command.")
    for name in os.listdir(target):
        p = os.path.join(target, name)
        shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.remove(p)
    tar = shutil.which("tar")
    if not tar:
        raise ExtractionError(f"Failed to extract tar.gz archive '{archive}'.")
    result = run_process([tar, "-xzf", archive, "-C", target], logger)
    if result.return_code != 0:
        raise ExtractionError(f"Failed to extract tar.gz archive '{archive}': "
                              f"{result.stderr.strip() or 'tar exited with code ' + str(result.return_code)}.")


def extract_archive(archive, dest, logger):
    """Extract *archive* into *dest*. Returns number of files copied."""
    kind = archive_type(archive)
    if kind is None:
        raise ExtractionError("Extraction only supported for '.zip' and '.tar.gz' file types.")
    os.makedirs(dest, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="appctl-extract-")
    try:
        if kind == "zip":
            _extract_zip(archive, tmp)
        else:
            _extract_targz(archive, tmp, logger)
        return _copy_tree(tmp, dest, logger)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _copy_tree(src, dest, logger):
    failed = []
    copied = 0
    for dirpath, dirs, files in os.walk(src):
        dirs.sort()
        rel_dir = os.path.relpath(dirpath, src)
        target_dir = dest if rel_dir == "." else os.path.join(dest, rel_dir)
        for f in sorted(files):
            rel = f if rel_dir == "." else os.path.join(rel_dir, f)
            rel_display = rel.replace(os.sep, "/")
            target = os.path.join(target_dir, f)
            try:
                os.makedirs(target_dir, exist_ok=True)
                if os.path.exists(target) and not os.access(target, os.W_OK):
                    raise PermissionError(target)
                shutil.copyfile(os.path.join(dirpath, f), target)
                copied += 1
            except OSError:
                logger.warning(f"Unable to copy '{rel_display}' to current directory.")
                failed.append(rel_display)
    if failed:
        raise ExtractionError(f"Failed to copy {len(failed)} file(s) from archive. "
                              "Check file permissions and try again.")
    return copied
