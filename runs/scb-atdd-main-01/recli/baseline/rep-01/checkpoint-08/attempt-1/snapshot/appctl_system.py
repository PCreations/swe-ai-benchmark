"""System requirements, version comparison, release lookups and self-update."""

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

import appctl_config
import appctl_db
import appctl_docker
import appctl_output as out
import appctl_process

MIN_COMPOSE_VERSION = "2.27.0"
MIN_RUNTIME_VERSION = "3.8.0"
RUNTIME_FALLBACK = "python3"
RUNTIME_RETRY_DELAYS = (0.5, 1.0)  # bounded backoff between attempts

DEFAULT_RELEASES_URL = "https://api.github.com/repos/appctl/appctl/releases?per_page=100"
DEFAULT_NIGHTLY_VERSION_URL = "https://raw.githubusercontent.com/appctl/builds/main/nightly/VERSION"
DEFAULT_NIGHTLY_URL = "https://raw.githubusercontent.com/appctl/builds/main/nightly/appctl-nightly.tar.gz"

LAST_UPDATE_CHECK_OPTION = "last_update_check"
UPDATE_CHECK_CACHE_OPTION = "update_check_result"

UPDATE_TYPES = ("major", "minor", "patch")
MACOS_UPDATE_ERROR = ("Self-update is not available. Please use your system package "
                      "manager to update.")


def is_darwin():
    return sys.platform == "darwin"


# ---------------------------------------------------------------------------
# Semantic versions
# ---------------------------------------------------------------------------

_SEMVER_RE = re.compile(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+.]?([0-9A-Za-z.\-]*))?")


def parse_version(text):
    """Return ((major, minor, patch), prerelease) or None."""
    m = _SEMVER_RE.search(str(text or "").strip())
    if not m:
        return None
    nums = tuple(int(x or 0) for x in m.group(1, 2, 3))
    pre = m.group(4) or ""
    return nums, pre


def _pre_key(pre):
    if not pre:
        return (1,)
    parts = []
    for p in re.split(r"[.\-]", pre):
        parts.append((0, int(p), "") if p.isdigit() else (1, 0, p))
    return (0, tuple(parts))


def compare_versions(a, b):
    """-1, 0 or 1 under semantic version comparison."""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        sa, sb = str(a), str(b)
        return (sa > sb) - (sa < sb)
    ka = (pa[0], _pre_key(pa[1]))
    kb = (pb[0], _pre_key(pb[1]))
    return (ka > kb) - (ka < kb)


def named_semver(new, current):
    """Return 'major'/'minor'/'patch' if `new` is newer than `current`, else None."""
    if compare_versions(new, current) <= 0:
        return None
    pn, pc = parse_version(new), parse_version(current)
    if pn is None or pc is None:
        return None
    if pn[0][0] > pc[0][0]:
        return "major"
    if pn[0][0] == pc[0][0] and pn[0][1] > pc[0][1]:
        return "minor"
    if pn[0][:2] == pc[0][:2] and pn[0][2] > pc[0][2]:
        return "patch"
    if pn[0] == pc[0]:
        return "patch"  # prerelease -> release of the same version
    return None


def is_nightly(version):
    v = str(version).lower()
    return "nightly" in v or "-alpha" in v


# ---------------------------------------------------------------------------
# Runtime binary resolution
# ---------------------------------------------------------------------------

def runtime_binary():
    for env in ("APPCTL_RUNTIME_BIN", "APPCTL_RUNTIME_BIN_USED"):
        v = os.environ.get(env)
        if v and v.strip():
            return v.strip()
    if sys.executable:
        return sys.executable
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            return found
    return RUNTIME_FALLBACK


def runtime_version():
    return "%d.%d.%d" % sys.version_info[:3]


def tool_dir():
    return os.path.dirname(os.path.abspath(__file__))


def archive_path():
    """Path of the zipapp archive when running from archive mode, else None."""
    candidates = [os.path.abspath(sys.argv[0])] if sys.argv and sys.argv[0] else []
    candidates.append(tool_dir())
    for c in candidates:
        if os.path.isfile(c) and zipfile.is_zipfile(c):
            return c
    return None


def binary_path():
    return archive_path() or os.path.join(tool_dir(), "appctl.py")


# ---------------------------------------------------------------------------
# System requirement checks
# ---------------------------------------------------------------------------

def _runtime_responsive():
    bin_ = appctl_docker.RUNTIME_BIN
    if shutil.which(bin_) is None and not os.path.isfile(bin_):
        return False
    try:
        res = subprocess.run([bin_, "ps"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0


def compose_version():
    """Return (installed, version string or None)."""
    found = False
    if shutil.which("docker-compose"):
        found = True
        res = appctl_process.run(["docker-compose", "version", "--short"])
        if res.success and parse_version(res.stdout):
            return True, res.stdout.strip()
    if shutil.which(appctl_docker.RUNTIME_BIN):
        res = appctl_process.run([appctl_docker.RUNTIME_BIN, "compose", "version", "--short"])
        if res.success and parse_version(res.stdout):
            return True, res.stdout.strip()
    return found, None


def runtime_missing_message():
    msg = ("Container runtime is not installed or not running. Please install and start "
           "the container runtime to run AppCtl.")
    if is_darwin():
        msg += " You can install it with your system package manager: brew install --cask docker"
    return msg


def check_requirements(fail):
    """Validate the host environment. `fail(msg)` must write the error and exit."""
    attempts = len(RUNTIME_RETRY_DELAYS) + 1
    ok = False
    for i in range(attempts):
        if _runtime_responsive():
            ok = True
            break
        if i < len(RUNTIME_RETRY_DELAYS):
            out.debug("Container runtime not responding, retrying in %ss." % RUNTIME_RETRY_DELAYS[i],
                      group="bootstrap")
            time.sleep(RUNTIME_RETRY_DELAYS[i])
    if not ok:
        fail(runtime_missing_message())

    installed, version = compose_version()
    if not installed and version is None:
        fail("Compose tool is not installed. Please install docker-compose to run AppCtl.")
    if version is None or compare_versions(version, MIN_COMPOSE_VERSION) < 0:
        fail("AppCtl requires compose tool version %s or above. Found: %s."
             % (MIN_COMPOSE_VERSION, version or "unknown"))

    rv = runtime_version()
    if compare_versions(rv, MIN_RUNTIME_VERSION) < 0:
        fail("AppCtl requires Python %s or above. Found: %s." % (MIN_RUNTIME_VERSION, rv))
    return True


# ---------------------------------------------------------------------------
# Remote release data
# ---------------------------------------------------------------------------

class FetchError(Exception):
    pass


def _fetch(url, timeout=30):
    import urllib.request
    import urllib.error
    req = urllib.request.Request(url, headers={"User-Agent": "AppCtl",
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise FetchError("Failed to get latest version (HTTP code %s)." % e.code)
    except Exception as e:  # noqa
        raise FetchError("Failed to get latest version (%s)." % (getattr(e, "reason", None) or e))


def releases_url():
    return os.environ.get("APPCTL_RELEASES_URL") or DEFAULT_RELEASES_URL


def nightly_version_url():
    return os.environ.get("APPCTL_NIGHTLY_VERSION_URL") or DEFAULT_NIGHTLY_VERSION_URL


def nightly_url():
    return os.environ.get("APPCTL_NIGHTLY_URL") or DEFAULT_NIGHTLY_URL


def _package_url(release):
    for asset in release.get("assets") or []:
        url = asset.get("browser_download_url") or ""
        if appctl_process.archive_type(url):
            return url
    return release.get("tarball_url") or release.get("zipball_url") or release.get("package_url") or ""


def fetch_releases():
    raw = _fetch(releases_url())
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise FetchError("Failed to parse release data.")
    if isinstance(data, dict):
        data = data.get("releases") or [data]
    return [r for r in data if isinstance(r, dict)]


def get_updates(current, filters=None):
    """Return list of {version, update_type, package_url}, ordered major/minor/patch."""
    if is_nightly(current):
        return get_nightly_updates(current)
    updates = {}
    for rel in fetch_releases():
        if rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or rel.get("version") or "").strip()
        if not tag:
            continue
        version = tag[1:] if tag[:1] in ("v", "V") else tag
        utype = named_semver(version, current)
        if not utype:
            continue
        if utype in updates and compare_versions(version, updates[utype]["version"]) <= 0:
            continue
        updates[utype] = {"version": version, "update_type": utype,
                          "package_url": _package_url(rel)}
    result = [updates[t] for t in UPDATE_TYPES if t in updates]
    if filters:
        result = [u for u in result if u["update_type"] in filters]
    return result


def get_nightly_updates(current):
    raw = _fetch(nightly_version_url())
    version = raw.decode("utf-8", "replace").strip()
    if not version or version == str(current):
        return []
    return [{"version": version, "update_type": "nightly", "package_url": nightly_url()}]


# ---------------------------------------------------------------------------
# Download, validate and install an update
# ---------------------------------------------------------------------------

class UpdateError(Exception):
    pass


def _download_to(url, dest):
    if os.path.isfile(url):
        shutil.copyfile(url, dest)
        return
    data = _fetch(url, timeout=300)
    with open(dest, "wb") as fh:
        fh.write(data)


def _archive_suffix(url):
    lower = url.lower().split("?", 1)[0]
    if lower.endswith(".zip"):
        return ".zip"
    if lower.endswith(".pyz"):
        return ".pyz"
    return ".tar.gz"


def _find_entry(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        if "appctl.py" in filenames:
            return dirpath
    return None


def _validate(entry_argv, cwd=None):
    env = dict(os.environ)
    tmp_root = tempfile.mkdtemp(prefix="appctl-validate-")
    env["APPCTL_ROOT_DIR"] = tmp_root
    env["APPCTL_CONFIG_PATH"] = os.path.join(tmp_root, "config.yml")
    env["APPCTL_DISABLE_AUTO_CHECK_UPDATE"] = "1"
    try:
        res = subprocess.run(entry_argv + ["cli", "version"], cwd=cwd, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             universal_newlines=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise UpdateError("The downloaded update is invalid: %s" % e)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    if res.returncode != 0 or not res.stdout.strip():
        detail = (res.stderr or res.stdout).strip()
        raise UpdateError("The downloaded update is broken%s" % ((": " + detail) if detail else "."))
    return res.stdout.strip()


def install_update(url):
    """Download, validate and install. The old installation is kept on failure."""
    work = tempfile.mkdtemp(prefix="appctl-update-")
    try:
        suffix = _archive_suffix(url)
        archive = os.path.join(work, "update" + suffix)
        try:
            _download_to(url, archive)
        except (FetchError, OSError) as e:
            raise UpdateError("Unable to download update: %s" % e)
        current_archive = archive_path()
        if suffix == ".pyz" or (current_archive and zipfile.is_zipfile(archive)
                                and not _zip_has_dir_entry(archive)):
            _validate([sys.executable, archive])
            target = current_archive or binary_path()
            _replace_file(archive, target)
            return
        extract_dir = os.path.join(work, "extract")
        os.makedirs(extract_dir)
        try:
            appctl_process.extract(archive, extract_dir)
        except appctl_process.ExtractionError as e:
            raise UpdateError("The downloaded update is invalid: %s" % e)
        src = _find_entry(extract_dir)
        if src is None:
            raise UpdateError("The downloaded update is invalid: appctl.py not found.")
        _validate([sys.executable, os.path.join(src, "appctl.py")], cwd=src)
        dest = tool_dir()
        if not os.access(dest, os.W_OK):
            raise UpdateError("%s is not writable by current user." % dest)
        failed = appctl_process._copy_overwrite(src, dest)
        if failed:
            raise UpdateError("There was an error overwriting existing files.")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _zip_has_dir_entry(path):
    try:
        with zipfile.ZipFile(path) as zf:
            return "__main__.py" not in zf.namelist()
    except zipfile.BadZipFile:
        return True


def _replace_file(new, target):
    if os.path.exists(target) and not os.access(target, os.W_OK):
        raise UpdateError("%s is not writable by current user." % target)
    mode = os.stat(target).st_mode if os.path.exists(target) else 0o755
    tmp = target + ".appctl-new"
    shutil.copyfile(new, tmp)
    os.chmod(tmp, mode | 0o111)
    os.replace(tmp, target)


# ---------------------------------------------------------------------------
# Automatic update checks
# ---------------------------------------------------------------------------

def auto_check_interval_days():
    raw = os.environ.get("APPCTL_AUTO_CHECK_UPDATE_DAYS")
    if raw is not None and str(raw).strip() != "":
        try:
            return max(0, int(float(raw)))
        except ValueError:
            pass
    return 1


def auto_check_enabled():
    if os.environ.get("APPCTL_DISABLE_AUTO_CHECK_UPDATE"):
        return False
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return False
    except (ValueError, AttributeError):
        return False
    return os.access(binary_path(), os.W_OK)


def auto_check_due(now=None):
    """True if a check should run now; records the first check timestamp."""
    now = int(now if now is not None else time.time())
    last = appctl_db.get_option(LAST_UPDATE_CHECK_OPTION)
    if not last:
        return True
    try:
        last = int(float(last))
    except ValueError:
        return True
    days = (now - last) // 86400
    return days >= auto_check_interval_days()


def maybe_auto_update(current, run_update):
    """Periodic update check; `run_update(updates)` triggers the update process."""
    if not auto_check_enabled():
        return
    try:
        if not auto_check_due():
            return
        appctl_db.update_option(LAST_UPDATE_CHECK_OPTION, str(int(time.time())))
        updates = get_updates(current)
        appctl_db.update_option(UPDATE_CHECK_CACHE_OPTION, json.dumps(updates))
    except Exception as e:  # noqa
        out.write_log("Warning", "Automatic update check failed: %s" % e)
        return
    if updates:
        run_update(updates)


def os_description():
    u = platform.uname()
    return "%s %s %s %s" % (u.system, u.release, u.version, u.machine)
