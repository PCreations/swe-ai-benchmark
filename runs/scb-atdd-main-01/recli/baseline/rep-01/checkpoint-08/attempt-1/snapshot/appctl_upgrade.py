"""Version upgrade orchestration for appctl.

Covers: revertable multi-step operations, versioned migrations (database and
container), sequential image pulls, global and per-project container upgrades,
compose tool auto-upgrade, rollback and post-upgrade cleanup.

Migration artifact convention
-----------------------------
Migrations are Python files named ``<YYYYMMDDHHMMSS>_<description>.py`` found in:

* the tool itself:   ``<tool dir>/migrations/<type>/``      (source ``appctl``)
* each extension:    ``<packages dir>/<pkg>/migrations/<type>/`` or
                     ``<packages dir>/<vendor>/<pkg>/migrations/<type>/``
                     (source ``<pkg>`` / ``<vendor>/<pkg>``)

where ``<type>`` is ``db`` or ``container``.  A migration defines ``up()`` and
optionally ``down()`` (module level, or methods of a ``Migration`` class).  It
fails by raising an exception or returning ``False``.

The record stored in the ``migrations`` table is ``<source>:<file stem>`` so
same-named migrations from different sources stay distinct.  Pending
migrations are ordered ascending by (file stem, source).
"""

import glob
import importlib.util
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import traceback

import appctl_config
import appctl_db
import appctl_docker
import appctl_output as out
import appctl_process

TOOL_SOURCE = "appctl"
MIGRATION_TYPES = ("db", "container")
MIGRATION_RE = re.compile(r"^\d+_[A-Za-z0-9_\-.]*\.py$")

MIN_DISK_BYTES = 5 * 1024 ** 3
DISK_SPACE_MSG = "Minimum 5GB disk space is required to run the AppCtl upgrade."
UPGRADE_FAILED_MSG = "There was some error while migrating. Please check logs."

VERSION_OPTION = "version"
IMG_OPTION_PREFIX = "img_version:"

# Target image versions managed by the tool (exact tag strings).
IMG_VERSIONS = {
    "appctl/nginx-proxy": "v1.0.0",
    "appctl/mariadb": "v1.0.0",
    "appctl/redis": "v1.0.0",
    "appctl/php": "v1.0.0",
    "appctl/nginx": "v1.0.0",
    "appctl/postfix": "v1.0.0",
    "appctl/mailhog": "v1.0.0",
}

# Global infrastructure containers: container name -> (compose service, image).
GLOBAL_CONTAINERS = {
    "appctl-global-nginx-proxy": ("global-nginx-proxy", "appctl/nginx-proxy"),
    "appctl-global-db": ("global-db", "appctl/mariadb"),
    "appctl-global-redis": ("global-redis", "appctl/redis"),
}

MIN_COMPOSE_VERSION = "2.27.0"
COMPOSE_DOWNLOAD_URL = ("https://github.com/docker/compose/releases/download/"
                        "v{version}/docker-compose-{os}-{arch}")


class UpgradeError(Exception):
    pass


class MigrationNotFound(UpgradeError):
    pass


# ---------------------------------------------------------------------------
# Revertable multi-step operations
# ---------------------------------------------------------------------------

class RevertableStepProcessor:
    """Run steps in order; on failure undo completed steps in reverse order.

    A step is ``(name, do, undo)``; ``do`` fails by raising or returning False.
    ``undo`` may be None (silently skipped during rollback).  Undo failures are
    logged and rollback continues.
    """

    def __init__(self):
        self.steps = []
        self.executed = []
        self.error = None

    def add_step(self, name, do, undo=None):
        self.steps.append((name, do, undo))
        return self

    def execute(self):
        for step in self.steps:
            name, do, _ = step
            out.debug("Executing step: %s" % name, group="upgrade")
            try:
                result = do()
            except Exception as e:  # noqa
                self.error = "%s: %s" % (name, e)
                out.write_log("Error", "Step '%s' failed: %s" % (name, e))
                out.debug(traceback.format_exc(), group="upgrade")
                self.executed.append(step)  # partial work may need undoing
                self.rollback()
                return False
            if result is False:
                self.error = "%s failed" % name
                out.write_log("Error", "Step '%s' failed." % name)
                self.executed.append(step)
                self.rollback()
                return False
            self.executed.append(step)
        return True

    def rollback(self):
        while self.executed:
            name, _, undo = self.executed.pop()
            if undo is None:
                continue
            out.write_log("Info", "Rolling back step: %s" % name)
            try:
                if undo() is False:
                    raise UpgradeError("undo returned failure")
            except Exception as e:  # noqa
                out.write_log("Error", "Rollback of step '%s' failed: %s" % (name, e))
        return True


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------

def tool_dir():
    return os.path.dirname(os.path.abspath(__file__))


def migration_sources():
    """Deterministic list of (source, base_dir) holding a ``migrations`` dir."""
    sources = [(TOOL_SOURCE, os.path.join(tool_dir(), "migrations"))]
    pkg = appctl_config.packages_dir()
    seen = set()
    if os.path.isdir(pkg):
        for depth in ("*", os.path.join("*", "*")):
            for d in sorted(glob.glob(os.path.join(pkg, depth, "migrations"))):
                if not os.path.isdir(d):
                    continue
                real = os.path.realpath(d)
                if real in seen:
                    continue
                seen.add(real)
                rel = os.path.relpath(os.path.dirname(d), pkg).replace(os.sep, "/")
                sources.append((rel, d))
    return sources


def record_name(source, stem):
    return "%s:%s" % (source, stem)


class Migration:
    def __init__(self, source, stem, path, mtype):
        self.source = source
        self.stem = stem
        self.path = path
        self.type = mtype
        self.name = record_name(source, stem)
        self._impl = None

    def sort_key(self):
        return (self.stem, self.source)

    def load(self):
        if self._impl is not None:
            return self._impl
        if not os.path.isfile(self.path):
            raise MigrationNotFound("Migration file not found: %s" % self.path)
        mod_name = "appctl_migration_%s_%s" % (
            re.sub(r"\W", "_", self.source), re.sub(r"\W", "_", self.stem))
        spec = importlib.util.spec_from_file_location(mod_name, self.path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        impl = module
        cls = getattr(module, "Migration", None)
        if isinstance(cls, type):
            impl = cls()
        if not callable(getattr(impl, "up", None)):
            raise UpgradeError("Migration %s does not define up()." % self.path)
        self._impl = impl
        return impl

    def up(self):
        return self.load().up()

    def down(self):
        down = getattr(self.load(), "down", None)
        if callable(down):
            return down()
        return None


def discover_migrations(mtype):
    found = []
    for source, base in migration_sources():
        d = os.path.join(base, mtype)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if not MIGRATION_RE.match(f):
                continue
            path = os.path.join(d, f)
            if os.path.isfile(path):
                found.append(Migration(source, f[:-3], path, mtype))
    return found


def pending_migrations(mtype):
    applied = {m["name"] for m in appctl_db.get_migrations(mtype)}
    pending = [m for m in discover_migrations(mtype) if m.name not in applied]
    pending.sort(key=Migration.sort_key)
    return pending


def has_pending_migrations():
    return any(pending_migrations(t) for t in MIGRATION_TYPES)


def run_migration_batch(migrations):
    """Run migrations in order. On failure roll back the batch and raise.

    Returns the list of completed migrations (for later rollback by caller).
    """
    completed = []
    for m in migrations:
        out.write_log("Info", "Running %s migration: %s" % (m.type, m.name))
        try:
            result = m.up()
            if result is False:
                raise UpgradeError("migration returned failure")
        except MigrationNotFound:
            rollback_migrations(completed)
            raise
        except Exception as e:  # noqa
            out.write_log("Error", "Migration %s failed: %s" % (m.name, e))
            out.debug(traceback.format_exc(), group="upgrade")
            # Undo whatever the failed migration may have partially done.
            _safe_down(m)
            rollback_migrations(completed)
            raise UpgradeError("Migration %s failed: %s" % (m.name, e))
        appctl_db.add_migration(m.name, m.type)
        completed.append(m)
    return completed


def _safe_down(m):
    try:
        m.down()
    except Exception as e:  # noqa
        out.write_log("Error", "Rollback of migration %s failed: %s" % (m.name, e))


def rollback_migrations(completed):
    for m in reversed(list(completed)):
        out.write_log("Info", "Rolling back migration: %s" % m.name)
        _safe_down(m)
        try:
            appctl_db.remove_migration(m.name, m.type)
        except Exception as e:  # noqa
            out.write_log("Error", "Unable to remove migration record %s: %s" % (m.name, e))
    del completed[:]


# ---------------------------------------------------------------------------
# Disk space
# ---------------------------------------------------------------------------

def _free_bytes(path):
    p = os.path.abspath(path)
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return shutil.disk_usage(p).free


def runtime_data_root():
    if not appctl_docker.runtime_installed():
        return None
    res = appctl_docker._run(["info", "--format", "{{.DockerRootDir}}"])
    root = res.stdout.strip() if res.success else ""
    return root or None


def check_disk_space():
    paths = [appctl_config.root_dir()]
    data_root = runtime_data_root()
    if data_root:
        paths.append(data_root)
    for p in paths:
        try:
            free = _free_bytes(p)
        except OSError:
            continue
        if free < MIN_DISK_BYTES:
            return False
    return True


# ---------------------------------------------------------------------------
# Image tracking
# ---------------------------------------------------------------------------

def target_versions():
    return dict(sorted(IMG_VERSIONS.items()))


def stored_versions():
    result = {}
    for img in IMG_VERSIONS:
        v = appctl_db.get_option(IMG_OPTION_PREFIX + img)
        if v:
            result[img] = v
    return result


def local_tags(image):
    res = appctl_docker._run(["image", "ls", image, "--format", "{{.Tag}}"])
    if not res.success:
        return []
    return [t.strip() for t in res.stdout.splitlines() if t.strip() and t.strip() != "<none>"]


def changed_images(fresh):
    """Images whose observed version differs (exact string) from the target."""
    stored = stored_versions()
    changed = {}
    for img, target in target_versions().items():
        current = stored.get(img)
        if current is not None:
            if current != target:
                changed[img] = (current, target)
            continue
        if fresh:
            continue
        tags = local_tags(img)
        if tags and target not in tags:
            changed[img] = (sorted(tags)[0], target)
    return changed


def pull_image(image_ref):
    if not appctl_docker._passthru(["pull", image_ref]):
        out.write_error("Unable to pull %s. Please check logs for more details." % image_ref)
        raise UpgradeError("Unable to pull %s." % image_ref)
    return True


def split_image(ref):
    """Split 'repo[:tag][@digest]' -> (repo, tag)."""
    ref = str(ref).split("@", 1)[0]
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        repo, tag = ref.rsplit(":", 1)
        return repo, tag
    return ref, "latest"


# ---------------------------------------------------------------------------
# Compose tool
# ---------------------------------------------------------------------------

def parse_semver(text):
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(text or ""))
    if not m:
        return None
    return tuple(int(x or 0) for x in m.groups())


def installed_compose_version():
    res = appctl_docker._run(["compose", "version", "--short"])
    if res.success:
        v = parse_semver(res.stdout)
        if v:
            return v
    if shutil.which("docker-compose"):
        res = appctl_process.run(["docker-compose", "version", "--short"])
        if res.success:
            return parse_semver(res.stdout)
    return None


def compose_plugin_path():
    return os.path.join(os.path.expanduser("~"), ".docker", "cli-plugins", "docker-compose")


def _download(url, dest):
    import urllib.request
    with urllib.request.urlopen(url, timeout=120) as resp, open(dest, "wb") as fh:
        shutil.copyfileobj(resp, fh)


def compose_upgrade_steps(processor):
    """Add compose-tool upgrade steps if installed version < minimum."""
    current = installed_compose_version()
    minimum = parse_semver(MIN_COMPOSE_VERSION)
    if current is None or current >= minimum:
        return
    target = compose_plugin_path()
    backup = target + ".appctl-backup"
    state = {"had_old": False}

    def do_backup():
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.lexists(target):
            shutil.copy2(target, backup)
            state["had_old"] = True
        return True

    def undo_backup():
        if state["had_old"] and os.path.exists(backup):
            os.replace(backup, target)
        elif not state["had_old"] and os.path.lexists(target):
            os.remove(target)
        return True

    def do_install():
        osname = "darwin" if sys.platform == "darwin" else "linux"
        machine = os.uname().machine.lower()
        arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
        url = COMPOSE_DOWNLOAD_URL.format(version=MIN_COMPOSE_VERSION, os=osname, arch=arch)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target))
        os.close(fd)
        try:
            _download(url, tmp)
            os.chmod(tmp, os.stat(tmp).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        v = installed_compose_version()
        if v is None or v < minimum:
            raise UpgradeError("Compose tool upgrade verification failed.")
        return True

    processor.add_step("Backup compose tool", do_backup, undo_backup)
    processor.add_step("Upgrade compose tool to %s" % MIN_COMPOSE_VERSION, do_install, None)
    processor.add_step("Remove compose tool backup",
                       lambda: (os.remove(backup) if os.path.exists(backup) else None) or True,
                       None)


# ---------------------------------------------------------------------------
# Global containers
# ---------------------------------------------------------------------------

def global_compose_file():
    for name in appctl_docker.BASE_COMPOSE_NAMES:
        p = os.path.join(appctl_config.root_dir(), "services", name)
        if os.path.isfile(p):
            return p
    return None


def _container_image(container):
    res = appctl_docker._run(["inspect", "-f", "{{.Config.Image}}", container])
    return res.stdout.strip() if res.success else None


def global_upgrade_steps(processor, changed):
    for container, (service, image) in sorted(GLOBAL_CONTAINERS.items()):
        if image not in changed:
            continue
        status = appctl_docker.container_status(container)
        if not status:
            continue
        _add_global_container_steps(processor, container, service, image,
                                    changed[image][1], status)


def _add_global_container_steps(processor, container, service, image, tag, status):
    backup = container + "_appctl_backup"
    ref = "%s:%s" % (image, tag)

    def stop_old():
        if status == "running" and not appctl_docker.stop_container(container):
            raise UpgradeError("Unable to stop %s." % container)
        return True

    def restart_old():
        if status == "running":
            return appctl_docker.start_container(container)
        return True

    def rename_old():
        if not appctl_docker._run(["rename", container, backup]).success:
            raise UpgradeError("Unable to rename %s." % container)
        return True

    def unrename_old():
        return appctl_docker._run(["rename", backup, container]).success

    def create_new():
        compose = global_compose_file()
        if compose:
            env = dict(os.environ)
            env["APPCTL_IMG_%s" % re.sub(r"\W", "_", image.split("/")[-1]).upper()] = tag
            ok = appctl_docker._passthru(
                ["compose", "-f", compose, "up", "-d", "--no-deps", service],
                cwd=os.path.dirname(compose), env=env)
        else:
            ok = appctl_docker.create_container(container, ref)
        if not ok:
            raise UpgradeError("Unable to start upgraded %s." % container)
        return True

    def remove_new():
        appctl_docker._run(["rm", "-f", container])
        return True

    def remove_backup():
        appctl_docker._run(["rm", "-f", backup])
        return True

    processor.add_step("Stop %s" % container, stop_old, restart_old)
    processor.add_step("Back up %s" % container, rename_old, unrename_old)
    processor.add_step("Start upgraded %s" % container, create_new, remove_new)
    # Backups are removed only after every step succeeded (see finalize hook).
    processor.cleanup = getattr(processor, "cleanup", [])
    processor.cleanup.append(remove_backup)


# ---------------------------------------------------------------------------
# Per-project containers
# ---------------------------------------------------------------------------

def project_images(files):
    services = appctl_docker.merged_config(files).get("services") or {}
    images = []
    if isinstance(services, dict):
        for svc in services.values():
            if isinstance(svc, dict) and svc.get("image"):
                images.append(str(svc["image"]))
    return images


def _rewrite_tags(text, changed):
    for img, (_, tag) in sorted(changed.items()):
        pattern = re.compile(r"(image:\s*[\"']?%s)(:[^\s\"'@]+)?" % re.escape(img))
        text = pattern.sub(lambda m: "%s:%s" % (m.group(1), tag), text)
    return text


def project_upgrade_steps(processor, changed):
    for site in appctl_db.get_sites():
        path = site.get("site_fs_path")
        if not path or not os.path.isdir(path):
            continue
        files = appctl_docker.compose_files(path)
        if not files:
            continue
        repos = {split_image(i)[0] for i in project_images(files)}
        site_changed = {img: v for img, v in changed.items() if img in repos}
        if not site_changed:
            out.debug("Skipping %s: no image changes." % site["site_url"], group="upgrade")
            continue
        _add_project_steps(processor, site, path, files, site_changed)


def _add_project_steps(processor, site, path, files, site_changed):
    name = site["site_url"]
    base = [f for f in files if os.path.basename(f) in appctl_docker.BASE_COMPOSE_NAMES]
    originals = {}

    def compose(*args):
        return appctl_docker._passthru(
            appctl_docker.compose_args(appctl_docker.compose_files(path), name) + list(args),
            cwd=path)

    def stop_old():
        if not compose("stop"):
            raise UpgradeError("Unable to stop containers of %s." % name)
        return True

    def start_old():
        return compose("up", "-d")

    def rewrite():
        for f in files:
            with open(f, "r", encoding="utf-8") as fh:
                text = fh.read()
            new = _rewrite_tags(text, site_changed)
            if new != text:
                originals[f] = text
                with open(f, "w", encoding="utf-8") as fh:
                    fh.write(new)
        return True

    def restore():
        for f, text in originals.items():
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(text)
        return True

    def up_new():
        if not compose("up", "-d", "--force-recreate", "--remove-orphans"):
            raise UpgradeError("Unable to start upgraded containers of %s." % name)
        return True

    def remove_new():
        return compose("rm", "-s", "-f")

    del base
    processor.add_step("Stop containers of %s" % name, stop_old, start_old)
    processor.add_step("Update compose images of %s" % name, rewrite, restore)
    processor.add_step("Start upgraded containers of %s" % name, up_new, remove_new)


# ---------------------------------------------------------------------------
# Finalization
# ---------------------------------------------------------------------------

def prune():
    label = "label=%s" % appctl_docker.LABEL_VENDOR
    for args in (["image", "prune", "-f", "--filter", label],
                 ["network", "prune", "-f", "--filter", label]):
        try:
            res = appctl_docker._run(args)
            if not res.success:
                out.write_log("Warning", "Cleanup failed: %s" % " ".join(args))
        except Exception as e:  # noqa
            out.write_log("Warning", "Cleanup failed: %s" % e)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def needs_upgrade(version):
    stored = appctl_db.get_option(VERSION_OPTION)
    if stored != str(version):
        return True
    return has_pending_migrations()


def run_upgrade(version, fail):
    """Run the full upgrade. `fail(msg)` must write the error and exit."""
    stored = appctl_db.get_option(VERSION_OPTION)
    fresh = not stored
    version_changed = stored != str(version)

    # 1. Disk space: before any mutation.
    if not check_disk_space():
        fail(DISK_SPACE_MSG)

    # 2. Discover everything up front (no mutation).
    db_pending = pending_migrations("db")
    container_pending = pending_migrations("container")

    runtime = appctl_docker.runtime_installed()
    completed = []

    # 3. Database migrations.
    try:
        completed += run_migration_batch(db_pending)
    except MigrationNotFound as e:
        fail(str(e))
    except UpgradeError as e:
        out.write_log("Error", str(e))
        fail(UPGRADE_FAILED_MSG)

    # 4. Container migrations.
    try:
        completed += run_migration_batch(container_pending)
    except MigrationNotFound as e:
        rollback_migrations(completed)
        fail(str(e))
    except UpgradeError as e:
        out.write_log("Error", str(e))
        rollback_migrations(completed)
        fail(UPGRADE_FAILED_MSG)

    # 5. Container image / compose upgrades.
    changed = {}
    processor = None
    if runtime and version_changed:
        try:
            compose_proc = RevertableStepProcessor()
            compose_upgrade_steps(compose_proc)
            if compose_proc.steps and not compose_proc.execute():
                out.warning("Unable to upgrade the compose tool; keeping the existing one.")
            changed = changed_images(fresh)
            processor = RevertableStepProcessor()
            for img, (_, tag) in sorted(changed.items()):
                ref = "%s:%s" % (img, tag)
                processor.add_step("Pull %s" % ref, (lambda r=ref: pull_image(r)), None)
            if changed:
                global_upgrade_steps(processor, changed)
                project_upgrade_steps(processor, changed)
            ok = processor.execute()
        except Exception as e:  # noqa
            out.write_log("Error", "Upgrade preparation failed: %s" % e)
            ok = False
        if not ok:
            rollback_migrations(completed)
            fail(UPGRADE_FAILED_MSG)
        for cleanup in getattr(processor, "cleanup", None) or []:
            try:
                cleanup()
            except Exception as e:  # noqa
                out.write_log("Warning", "Cleanup failed: %s" % e)

    # 6. Finalization.
    for img, target in target_versions().items():
        if img in changed or fresh or not appctl_db.get_option(IMG_OPTION_PREFIX + img):
            appctl_db.update_option(IMG_OPTION_PREFIX + img, target)
    appctl_db.update_option(VERSION_OPTION, str(version))
    if runtime and version_changed and not fresh:
        prune()
    out.write_log("Info", "Upgrade to %s complete." % version)
    return True


def store_dump():
    return json.dumps({"version": appctl_db.get_option(VERSION_OPTION),
                       "images": stored_versions()})
