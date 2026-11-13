"""System requirement checks, release lookup and self-update helpers."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

import container_ops
import runtime_support
from upgrade import parse_semver, semver_lt

MIN_COMPOSE_VERSION = "2.0.0"
MIN_HOST_RUNTIME = (3, 8)
RUNTIME_ATTEMPTS = 3
RUNTIME_BACKOFF = 0.25  # seconds, doubled after each failed attempt

DEFAULT_RELEASES_URL = "https://api.github.com/repos/appctl/appctl/releases?per_page=100"
DEFAULT_NIGHTLY_URL = "https://appctl.invalid/nightly/version.json"
DEFAULT_NIGHTLY_PACKAGE_URL = "https://appctl.invalid/nightly/appctl.zip"
MAC_UPDATE_ERROR = ("Error: Self-update is not available. "
                    "Please use your system package manager to update.")
UPDATE_TYPES = ("patch", "minor", "major")


class RequirementError(Exception):
    pass


def is_mac():
    return sys.platform == "darwin"


def is_nightly(version):
    return "nightly" in str(version).lower()


# --------------------------------------------------------------------------
# System requirements
# --------------------------------------------------------------------------

def _quiet_run(cmd):
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return res


def check_runtime(logger):
    if not container_ops.runtime_available():
        msg = container_ops.NOT_INSTALLED
        if is_mac():
            msg += "\nInstall it with: brew install --cask docker"
        raise RequirementError(msg)
    binary = container_ops.resolve_runtime_bin()
    delay = RUNTIME_BACKOFF
    for attempt in range(1, RUNTIME_ATTEMPTS + 1):
        res = _quiet_run([binary, "version"])
        if res is not None and res.returncode == 0:
            return binary
        logger.debug_msg(f"Container runtime check {attempt}/{RUNTIME_ATTEMPTS} failed.",
                         "bootstrap")
        if attempt < RUNTIME_ATTEMPTS:
            time.sleep(delay)
            delay *= 2
    msg = ("Error: Container runtime is not running or not responding. "
           "Please make sure it is installed and running.")
    if is_mac():
        msg += "\nInstall it with: brew install --cask docker"
    raise RequirementError(msg)


def check_compose(logger):
    try:
        cmd = container_ops.Runtime(logger).compose_cmd()
    except container_ops.RuntimeMissing:
        cmd = None
    res = _quiet_run(cmd + ["version"]) if cmd else None
    if res is None or res.returncode != 0:
        raise RequirementError("Error: Compose tool is not installed. "
                               "Please install the compose tool to run AppCtl.")
    version = parse_semver(res.stdout)
    if version is None:
        raise RequirementError("Error: Unable to determine the compose tool version.")
    text = "%d.%d.%d" % version[:3]
    if semver_lt(text, MIN_COMPOSE_VERSION):
        raise RequirementError(f"Error: Compose tool version {text} is too old. "
                               f"AppCtl requires version {MIN_COMPOSE_VERSION} or newer.")


def check_host_runtime():
    if sys.version_info[:2] < MIN_HOST_RUNTIME:
        need = ".".join(str(p) for p in MIN_HOST_RUNTIME)
        raise RequirementError(f"Error: Python {need} or newer is required to run AppCtl.")


def check_requirements(logger):
    check_runtime(logger)
    check_compose(logger)
    check_host_runtime()


# --------------------------------------------------------------------------
# Releases
# --------------------------------------------------------------------------

def _fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "appctl"})
    with urllib.request.urlopen(req, timeout=20) as fh:
        return fh.read()


def _asset_url(release):
    assets = release.get("assets") or []
    for asset in assets:
        name = str(asset.get("name", ""))
        if runtime_support.archive_type(name):
            return asset.get("browser_download_url")
    if assets:
        return assets[0].get("browser_download_url")
    return release.get("zipball_url") or release.get("html_url")


def stable_releases():
    url = os.environ.get("APPCTL_RELEASES_URL") or DEFAULT_RELEASES_URL
    try:
        data = json.loads(_fetch(url).decode("utf-8"))
    except Exception as e:
        raise RequirementError(f"Error: Failed to get latest version ({e}).")
    if not isinstance(data, list):
        raise RequirementError("Error: Failed to get latest version (unexpected response).")
    found = []
    for rel in data:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        version = str(rel.get("tag_name") or rel.get("name") or "").lstrip("vV")
        if parse_semver(version) is None:
            continue
        found.append({"version": version, "package_url": _asset_url(rel)})
    return found


def nightly_release():
    url = os.environ.get("APPCTL_NIGHTLY_URL") or DEFAULT_NIGHTLY_URL
    try:
        raw = _fetch(url).decode("utf-8").strip()
    except Exception as e:
        raise RequirementError(f"Error: Failed to get nightly version ({e}).")
    try:
        data = json.loads(raw)
    except ValueError:
        data = raw.splitlines()[0] if raw else ""
    if isinstance(data, dict):
        version = str(data.get("version", "")).lstrip("vV")
        package = data.get("package_url")
    else:
        version = str(data).lstrip("vV")
        package = None
    package = package or os.environ.get("APPCTL_NIGHTLY_PACKAGE_URL") or DEFAULT_NIGHTLY_PACKAGE_URL
    return {"version": version, "package_url": package}


def update_type(current, version):
    c, v = parse_semver(current), parse_semver(version)
    if v[0] != c[0]:
        return "major"
    if v[1] != c[1]:
        return "minor"
    return "patch"


def find_updates(current, only=None):
    """Return the newest available update per update type (ascending)."""
    if is_nightly(current):
        rel = nightly_release()
        if not rel["version"] or rel["version"] == current:
            return []
        items = [{"version": rel["version"], "update_type": "nightly",
                  "package_url": rel["package_url"]}]
        return items
    best = {}
    for rel in stable_releases():
        if not semver_lt(current, rel["version"]):
            continue
        kind = update_type(current, rel["version"])
        if kind not in best or semver_lt(best[kind]["version"], rel["version"]):
            best[kind] = {"version": rel["version"], "update_type": kind,
                          "package_url": rel["package_url"]}
    kinds = [only] if only else list(UPDATE_TYPES)
    return [best[k] for k in kinds if k in best]


def latest_stable():
    rels = stable_releases()
    if not rels:
        return None
    best = rels[0]
    for rel in rels[1:]:
        if semver_lt(best["version"], rel["version"]):
            best = rel
    return best


# --------------------------------------------------------------------------
# Self-update
# --------------------------------------------------------------------------

def _download(url, directory):
    name = os.path.basename(url.split("?", 1)[0]) or "appctl.zip"
    if runtime_support.archive_type(name) is None:
        name += ".zip"
    target = os.path.join(directory, name)
    try:
        data = _fetch(url)
    except Exception as e:
        raise RequirementError(f"Error: Failed to download update from '{url}': {e}.")
    with open(target, "wb") as fh:
        fh.write(data)
    return target


def _find_entry(tree):
    for dirpath, dirs, files in os.walk(tree):
        dirs.sort()
        if "appctl.py" in files:
            return os.path.join(dirpath, "appctl.py")
    return None


def install_update(url, tool_dir, logger):
    """Download, validate and install a release archive into *tool_dir*."""
    work = tempfile.mkdtemp(prefix="appctl-update-")
    try:
        archive = _download(url, work)
        extracted = os.path.join(work, "extracted")
        try:
            runtime_support.extract_archive(archive, extracted, logger)
        except (runtime_support.ExtractionError, OSError) as e:
            raise RequirementError(f"Error: The downloaded update is invalid: {e}")
        entry = _find_entry(extracted)
        if entry is None:
            raise RequirementError("Error: The downloaded update is invalid: "
                                   "no appctl entry point found.")
        probe_root = os.path.join(work, "probe-root")
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env.update({"APPCTL_ROOT_DIR": probe_root,
                    "APPCTL_CACHE_DIR": os.path.join(probe_root, "cache"),
                    "APPCTL_DISABLE_AUTO_CHECK_UPDATE": "1"})
        try:
            res = subprocess.run([sys.executable, entry, "cli", "version"], env=env,
                                 capture_output=True, text=True, timeout=60,
                                 stdin=subprocess.DEVNULL, cwd=work)
        except (OSError, subprocess.SubprocessError) as e:
            raise RequirementError(f"Error: The downloaded update is invalid: {e}")
        if res.returncode != 0 or not res.stdout.strip().startswith("appctl"):
            raise RequirementError("Error: The downloaded update failed validation: "
                                   + (res.stderr.strip() or res.stdout.strip() or
                                      f"exit code {res.returncode}"))
        source = os.path.dirname(entry)
        _replace_tree(source, tool_dir, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _replace_tree(source, dest, work):
    backup = os.path.join(work, "backup")
    replaced = []
    try:
        for dirpath, dirs, files in os.walk(source):
            rel_dir = os.path.relpath(dirpath, source)
            for f in sorted(files):
                rel = f if rel_dir == "." else os.path.join(rel_dir, f)
                target = os.path.join(dest, rel)
                if os.path.exists(target):
                    os.makedirs(os.path.dirname(os.path.join(backup, rel)), exist_ok=True)
                    shutil.copy2(target, os.path.join(backup, rel))
                    replaced.append((rel, True))
                else:
                    replaced.append((rel, False))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                tmp = target + ".appctl-new"
                shutil.copyfile(os.path.join(dirpath, f), tmp)
                os.replace(tmp, target)
    except OSError as e:
        for rel, existed in reversed(replaced):
            target = os.path.join(dest, rel)
            try:
                if existed:
                    shutil.copy2(os.path.join(backup, rel), target)
                elif os.path.exists(target):
                    os.remove(target)
            except OSError:
                pass
        raise RequirementError(f"Error: Unable to install update: {e}")


# --------------------------------------------------------------------------
# var_export
# --------------------------------------------------------------------------

def _php_scalar(value):
    if value is None:
        return "NULL"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def var_export(value, indent=0):
    pad = "  " * indent
    if isinstance(value, dict):
        items = list(value.items())
    elif isinstance(value, list):
        items = list(enumerate(value))
    else:
        return _php_scalar(value)
    lines = ["array ("]
    for k, v in items:
        key = k if isinstance(k, int) else _php_scalar(str(k))
        if isinstance(v, (dict, list)):
            lines.append(f"{pad}  {key} => ")
            lines.append(f"{pad}  {var_export(v, indent + 1)},")
        else:
            lines.append(f"{pad}  {key} => {_php_scalar(v)},")
    lines.append(f"{pad})")
    return "\n".join(lines)
