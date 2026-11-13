"""Host environment helpers: OS detection, runtime binary resolution, system
requirement checks, semantic versions, release lookup and self-update."""

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

from appctl_output import OUT, OutputError
from appctl_process import proc_run

HERE = os.path.dirname(os.path.abspath(__file__))
FALLBACK_RUNTIME = "docker"
MIN_COMPOSE_VERSION = "2.0.0"
MIN_PYTHON_VERSION = (3, 8, 0)
RUNTIME_ATTEMPTS = 4
RUNTIME_BACKOFF = 0.25  # seconds, doubled after each failed attempt
DEFAULT_RELEASES_URL = "https://api.github.com/repos/appctl/appctl/releases"
DEFAULT_NIGHTLY_URL = "https://appctl.invalid/nightly/version.json"
BREW_HINT = ("Please install it using your system package manager: "
             "brew install --cask docker")
RUNTIME_MISSING = ("Error: Container runtime is not installed. Please install "
                   "the container runtime to run AppCtl.")
RUNTIME_DOWN = ("Error: Container runtime is not running or not responding. "
                "Please start the container runtime and try again.")
UPDATE_REFUSED = ("Error: Self-update is not available. Please use your "
                  "system package manager to update.")
MACOS_RUNTIME_INSTRUCTIONS = (
    "Container runtime configuration (macOS): make sure the container "
    "runtime application is running and allow it to share your home "
    "directory (Settings > Resources > File sharing).")


class SystemError_(OutputError):
    pass


# ---------------------------------------------------------------------------
# Host
# ---------------------------------------------------------------------------

def host_os():
    override = os.environ.get("APPCTL_OS_OVERRIDE")
    if override:
        return override
    return platform.system()


def is_macos():
    return host_os().lower() in ("darwin", "macos", "mac")


# ---------------------------------------------------------------------------
# Runtime binary resolution
# ---------------------------------------------------------------------------

def resolve_runtime_bin():
    """Configured runtime command (env, then system default, then name)."""
    for var in ("APPCTL_RUNTIME_BIN", "APPCTL_RUNTIME_BIN_USED"):
        v = os.environ.get(var)
        if v and v.strip():
            return v.strip()
    found = shutil.which(FALLBACK_RUNTIME)
    if found:
        return found
    return FALLBACK_RUNTIME


def runtime_path():
    """Absolute executable path of the resolved runtime, or None."""
    rt = resolve_runtime_bin()
    if os.sep in rt:
        return rt if os.path.isfile(rt) and os.access(rt, os.X_OK) else None
    return shutil.which(rt)


# ---------------------------------------------------------------------------
# Semantic versions
# ---------------------------------------------------------------------------

_SEMVER_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+.]?(.*))?$")


def parse_version(text):
    m = _SEMVER_RE.match(str(text or "").strip())
    if not m:
        return None
    nums = tuple(int(g or 0) for g in m.groups()[:3])
    pre = (m.group(4) or "").split("+", 1)[0]
    return nums, pre


def _pre_key(pre):
    if not pre:
        return (1,)
    parts = []
    for p in re.split(r"[.-]", pre):
        parts.append((0, int(p), "") if p.isdigit() else (1, 0, p))
    return (0, tuple(parts))


def version_key(text):
    p = parse_version(text)
    if p is None:
        return None
    return p[0], _pre_key(p[1])


def compare_versions(a, b):
    ka, kb = version_key(a), version_key(b)
    if ka is None or kb is None:
        return 0 if str(a) == str(b) else None
    return (ka > kb) - (ka < kb)


def is_nightly(version):
    return "nightly" in str(version).lower()


def update_type(current, candidate):
    c = parse_version(current)
    n = parse_version(candidate)
    if c is None or n is None:
        return None
    if version_key(candidate) <= version_key(current):
        return None
    if n[0][0] > c[0][0]:
        return "major"
    if n[0][1] > c[0][1]:
        return "minor"
    return "patch"


def _first_version(text):
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(text or ""))
    if not m:
        return None
    return tuple(int(g or 0) for g in m.groups())


# ---------------------------------------------------------------------------
# System requirement checks
# ---------------------------------------------------------------------------

def _fail(message):
    raise SystemError_(message)


def check_requirements():
    rt = runtime_path()
    if rt is None:
        msg = RUNTIME_MISSING
        if is_macos():
            msg += "\n" + BREW_HINT
        _fail(msg)
    delay = RUNTIME_BACKOFF
    ok = False
    for attempt in range(RUNTIME_ATTEMPTS):
        r = proc_run([rt, "info"])
        if r.return_code == 0:
            ok = True
            break
        OUT.log("Container runtime check failed (attempt %d/%d)."
                % (attempt + 1, RUNTIME_ATTEMPTS))
        if attempt + 1 < RUNTIME_ATTEMPTS:
            time.sleep(delay)
            delay *= 2
    if not ok:
        msg = RUNTIME_DOWN
        if is_macos():
            msg += "\nIf it is not installed, " + BREW_HINT[0].lower() + \
                BREW_HINT[1:]
        _fail(msg)

    version = None
    candidates = [[rt, "compose", "version", "--short"]]
    legacy = shutil.which("docker-compose")
    if legacy:
        candidates.append([legacy, "version", "--short"])
    found = False
    for cmd in candidates:
        r = proc_run(cmd)
        if r.return_code != 0:
            continue
        v = _first_version(r.stdout)
        if v is None:
            continue
        found = True
        version = v
        break
    if not found:
        _fail("Error: Compose tool is not installed. Please install the "
              "compose tool to run AppCtl.")
    minimum = _first_version(MIN_COMPOSE_VERSION)
    if version < minimum:
        _fail("Error: AppCtl requires compose tool version %s or newer, "
              "found %s." % (MIN_COMPOSE_VERSION,
                             ".".join(str(x) for x in version)))
    if tuple(sys.version_info[:3]) < MIN_PYTHON_VERSION:
        _fail("Error: AppCtl requires Python %s or newer, found %s."
              % (".".join(map(str, MIN_PYTHON_VERSION)),
                 platform.python_version()))


# ---------------------------------------------------------------------------
# Releases
# ---------------------------------------------------------------------------

def _fetch(url, timeout=15):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as fh:
            return fh.read()
    except Exception as e:  # noqa: BLE001
        raise SystemError_("Error: Unable to fetch %s: %s" % (url, e))


def releases_url():
    return os.environ.get("APPCTL_RELEASES_URL") or DEFAULT_RELEASES_URL


def nightly_url():
    return os.environ.get("APPCTL_NIGHTLY_URL") or DEFAULT_NIGHTLY_URL


def _release_entries(data):
    if isinstance(data, dict):
        data = [data]
    out = []
    for rel in data if isinstance(data, list) else []:
        if not isinstance(rel, dict):
            continue
        tag = rel.get("tag_name") or rel.get("version") or rel.get("name")
        if not tag:
            continue
        version = str(tag).strip()
        if version[:1] in ("v", "V"):
            version = version[1:]
        url = rel.get("package_url")
        assets = rel.get("assets") or []
        if not url and assets and isinstance(assets[0], dict):
            url = assets[0].get("browser_download_url")
        out.append({"version": version, "package_url": url})
    return out


def stable_releases():
    raw = _fetch(releases_url())
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise SystemError_("Error: Invalid response from the releases API.")
    return _release_entries(data)


def nightly_release():
    raw = _fetch(nightly_url()).decode("utf-8", "replace").strip()
    try:
        entries = _release_entries(json.loads(raw))
    except ValueError:
        parts = raw.split()
        entries = [{"version": parts[0].lstrip("vV"),
                    "package_url": parts[1] if len(parts) > 1 else None}] \
            if parts else []
    return entries[0] if entries else None


def available_updates(current, kind=None):
    """Newest release per update type, newer than ``current``."""
    if is_nightly(current):
        rel = nightly_release()
        if rel is None or rel["version"] == current:
            return []
        return [{"version": rel["version"], "update_type": "nightly",
                 "package_url": rel["package_url"]}]
    best = {}
    for rel in stable_releases():
        t = update_type(current, rel["version"])
        if t is None:
            continue
        if t not in best or version_key(rel["version"]) > \
                version_key(best[t]["version"]):
            best[t] = {"version": rel["version"], "update_type": t,
                       "package_url": rel["package_url"]}
    order = ["patch", "minor", "major"]
    if kind:
        order = [kind]
    return [best[t] for t in order if t in best]


def latest_stable():
    rels = [r for r in stable_releases() if version_key(r["version"])]
    if not rels:
        return None
    return max(rels, key=lambda r: version_key(r["version"]))


# ---------------------------------------------------------------------------
# Self-update
# ---------------------------------------------------------------------------

def _safe_members(tf):
    members = tf.getmembers()
    for m in members:
        name = m.name
        if name.startswith("/") or ".." in name.split("/"):
            raise SystemError_("Error: Downloaded update contains unsafe "
                               "path: %s" % name)
        if m.issym() or m.islnk() or m.isdev():
            raise SystemError_("Error: Downloaded update contains "
                               "unsupported entry: %s" % name)
    return members


def _program_dir(extracted):
    if os.path.isfile(os.path.join(extracted, "appctl.py")):
        return extracted
    entries = [e for e in os.listdir(extracted)
               if os.path.isdir(os.path.join(extracted, e))]
    if len(entries) == 1:
        sub = os.path.join(extracted, entries[0])
        if os.path.isfile(os.path.join(sub, "appctl.py")):
            return sub
    return None


def install_update(url, expected_version=None, target_dir=HERE):
    """Download, validate and install a distribution archive."""
    if not url:
        raise SystemError_("Error: No download URL available for the update.")
    work = tempfile.mkdtemp(prefix="appctl-update-")
    try:
        archive = os.path.join(work, "dist.tar.gz")
        with open(archive, "wb") as fh:
            fh.write(_fetch(url, timeout=60))
        invalid = SystemError_("Error: The downloaded update is not a valid "
                               "AppCtl distribution. Keeping the current "
                               "version.")
        try:
            if not tarfile.is_tarfile(archive):
                raise invalid
            extracted = os.path.join(work, "x")
            os.makedirs(extracted)
            with tarfile.open(archive, "r:*") as tf:
                members = _safe_members(tf)
                for m in members:
                    tf.extract(m, extracted)
        except (tarfile.TarError, OSError, EOFError):
            raise invalid
        src = _program_dir(extracted)
        if src is None:
            raise invalid
        env = dict(os.environ)
        env["APPCTL_ROOT_DIR"] = os.path.join(work, "root")
        env["APPCTL_CONFIG_PATH"] = os.path.join(work, "root", "config.yml")
        env["APPCTL_DISABLE_AUTO_CHECK_UPDATE"] = "1"
        try:
            r = subprocess.run([sys.executable, os.path.join(src, "appctl.py"),
                                "cli", "version"], capture_output=True,
                               text=True, env=env, timeout=60,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            raise invalid
        got = r.stdout.strip().split()[-1] if r.stdout.strip() else ""
        if r.returncode != 0 or not got or \
                (expected_version and got != expected_version):
            raise invalid
        _replace_files(src, target_dir)
        return got
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _replace_files(src, target):
    files = []
    for root, _dirs, names in os.walk(src):
        for n in names:
            if "__pycache__" in root:
                continue
            p = os.path.join(root, n)
            files.append(os.path.relpath(p, src))
    backups = []
    try:
        for rel in sorted(files):
            dest = os.path.join(target, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + ".appctl-new"
            shutil.copy2(os.path.join(src, rel), tmp)
            bak = None
            if os.path.exists(dest):
                bak = dest + ".appctl-old"
                shutil.copy2(dest, bak)
            os.replace(tmp, dest)
            backups.append((dest, bak))
    except OSError as e:
        for dest, bak in reversed(backups):
            try:
                if bak:
                    os.replace(bak, dest)
                else:
                    os.unlink(dest)
            except OSError:
                pass
        raise SystemError_("Error: Unable to install the update: %s" % e)
    for _dest, bak in backups:
        if bak:
            try:
                os.unlink(bak)
            except OSError:
                pass
    shutil.rmtree(os.path.join(target, "__pycache__"), ignore_errors=True)


# ---------------------------------------------------------------------------
# Uninstall helpers
# ---------------------------------------------------------------------------

TOOL_LABEL = "org.appctl"


def remove_labeled_resources():
    rt = runtime_path() or resolve_runtime_bin()
    label = "label=%s" % TOOL_LABEL

    def ids(args):
        r = proc_run([rt] + args)
        if r.return_code != 0:
            return []
        return sorted({l.strip() for l in r.stdout.splitlines() if l.strip()})

    containers = ids(["ps", "-a", "-q", "--filter", label])
    if containers:
        proc_run([rt, "rm", "-f"] + containers)
    networks = ids(["network", "ls", "-q", "--filter", label])
    if networks:
        proc_run([rt, "network", "rm"] + networks)
    volumes = ids(["volume", "ls", "-q", "--filter", label])
    if volumes:
        proc_run([rt, "volume", "rm", "-f"] + volumes)
    images = ids(["images", "-q", "--filter", label])
    if images:
        proc_run([rt, "rmi", "-f"] + images)


def archive_mode():
    """True when running from a single-file archive (zipapp)."""
    main = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    return os.path.isfile(main) and main.endswith((".pyz", ".phar")) or \
        not os.path.isdir(HERE)
