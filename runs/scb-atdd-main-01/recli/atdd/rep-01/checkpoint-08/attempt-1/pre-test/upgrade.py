"""Version upgrade orchestration.

Runs when the stored tool version differs from the running tool version:

1. disk space check (no mutation before it passes)
2. compose tool auto-upgrade (self-restoring, never fatal)
3. database migrations          (batch rollback)
4. container migrations         (batch rollback)
5. sequential image pulls for changed images
6. global container upgrade      (revertable)
7. per-project container upgrade (revertable)
8. finalization: persist image versions + tool version, prune (non-fatal)

Every mutating stage is a step of a single ``RevertableSteps`` sequence so a
failure at any point restores the pre-upgrade observable state.
"""
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile

import runtime_support
import container_ops

MIN_FREE_BYTES = 5 * 1024 ** 3
DISK_ERROR = "Error: Minimum 5GB disk space is required to upgrade appctl."
OVERALL_ERROR = "Error: There was some error while migrating. Please check logs."
MIGRATION_TYPES = ("db", "container")
TOOL_SOURCE = "appctl"
MIN_COMPOSE_VERSION = "2.0.0"
COMPOSE_DOWNLOAD_URL = os.environ.get(
    "APPCTL_COMPOSE_DOWNLOAD_URL",
    "https://github.com/docker/compose/releases/download/v{version}/docker-compose-{os}-{arch}")
IMAGE_OPTION_PREFIX = "image:"
GLOBAL_CONTAINER_PREFIX = "appctl-global-"

# Built-in target image versions (repository -> tag).
DEFAULT_IMAGE_VERSIONS = {
    "appctl/nginx-proxy": "v0.1.0",
    "appctl/mariadb": "v0.1.0",
    "appctl/redis": "v0.1.0",
    "appctl/php": "v0.1.0",
}


class UpgradeError(Exception):
    """Raised with a user-facing error message."""


# --------------------------------------------------------------------------
# Revertable steps
# --------------------------------------------------------------------------

class RevertableSteps:
    """Run steps in order; on failure undo the completed ones in reverse."""

    def __init__(self, logger):
        self.logger = logger
        self.steps = []
        self.done = []

    def add(self, name, up, down=None):
        self.steps.append((name, up, down))
        return self

    def execute(self):
        """Run all steps. Re-raises the first failure after rolling back."""
        self.done = []
        for name, up, down in self.steps:
            try:
                self.logger.log(f"Upgrade step: {name}")
                up()
            except BaseException:
                self.logger.log(f"Upgrade step failed: {name}; rolling back.")
                self.rollback()
                raise
            self.done.append((name, up, down))
        return True

    def rollback(self):
        while self.done:
            name, _up, down = self.done.pop()
            if down is None:
                continue
            try:
                down()
            except Exception as e:  # undo failures are logged; continue
                self.logger.log(f"Rollback of step '{name}' failed: {e}")


# --------------------------------------------------------------------------
# Migrations
# --------------------------------------------------------------------------

class Migration:
    def __init__(self, source, stem, path, mtype):
        self.source = source
        self.stem = stem
        self.path = path
        self.type = mtype

    @property
    def identity(self):
        # Keeps same-named migrations from different sources distinct.
        return f"{self.source}:{self.stem}"

    @property
    def sort_key(self):
        return (self.stem, self.source)

    def load(self):
        if not os.path.isfile(self.path):
            raise UpgradeError(f"Error: Migration file not found: {self.path}")
        mod_name = "appctl_migration_" + re.sub(r"[^A-Za-z0-9_]", "_",
                                                f"{self.type}_{self.identity}")
        spec = importlib.util.spec_from_file_location(mod_name, self.path)
        if spec is None or spec.loader is None:
            raise UpgradeError(f"Error: Migration file not found: {self.path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


def migration_sources(tool_dir, packages_dir):
    """Yield (source-name, migrations-base-dir) pairs, tool first."""
    yield TOOL_SOURCE, os.path.join(tool_dir, "migrations")
    if packages_dir and os.path.isdir(packages_dir):
        for vendor in sorted(os.listdir(packages_dir)):
            vdir = os.path.join(packages_dir, vendor)
            if not os.path.isdir(vdir):
                continue
            for package in sorted(os.listdir(vdir)):
                pdir = os.path.join(vdir, package)
                if os.path.isdir(pdir):
                    yield f"{vendor}/{package}", os.path.join(pdir, "migrations")


def discover_migrations(mtype, tool_dir, packages_dir, applied):
    found = []
    for source, base in migration_sources(tool_dir, packages_dir):
        d = os.path.join(base, mtype)
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if not name.endswith(".py") or name.startswith(("_", ".")):
                continue
            path = os.path.join(d, name)
            if not os.path.isfile(path):
                continue
            m = Migration(source, name[:-3], path, mtype)
            if m.identity not in applied:
                found.append(m)
    found.sort(key=lambda m: m.sort_key)
    return found


class MigrationBatch:
    """Executes pending migrations of one type with batch rollback."""

    def __init__(self, mtype, db, logger, tool_dir, packages_dir):
        self.type = mtype
        self.db = db
        self.logger = logger
        self.tool_dir = tool_dir
        self.packages_dir = packages_dir
        self.completed = []  # (migration, module)

    def run(self):
        applied = {m["migration"] for m in self.db.get_migrations(self.type)}
        pending = discover_migrations(self.type, self.tool_dir, self.packages_dir, applied)
        if not pending:
            return
        self.completed = []
        for m in pending:
            try:
                module = m.load()
                self.logger.log(f"Running {self.type} migration {m.identity}")
                up = getattr(module, "up", None)
                if up is not None:
                    up()
                self.db.insert_migration(m.identity, self.type)
            except UpgradeError:
                self.rollback()
                raise
            except Exception as e:
                self.logger.log(f"Migration {m.identity} failed: {e!r}")
                self.rollback()
                raise UpgradeError(
                    f"Error: Migration {m.identity} ({self.type}) failed: {e}") from e
            self.completed.append((m, module))

    def rollback(self):
        while self.completed:
            m, module = self.completed.pop()
            try:
                down = getattr(module, "down", None)
                if down is not None:
                    down()
            except Exception as e:
                self.logger.log(f"Rollback of migration {m.identity} failed: {e!r}")
            try:
                self.db.delete_migration(m.identity, self.type)
            except Exception as e:
                self.logger.log(f"Unable to delete migration record {m.identity}: {e!r}")


# --------------------------------------------------------------------------
# Disk space
# --------------------------------------------------------------------------

def _free_overrides():
    raw = os.environ.get("APPCTL_DISK_FREE_BYTES")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def free_bytes(path):
    overrides = _free_overrides()
    for key in (path, os.path.realpath(path)):
        if key in overrides:
            return int(overrides[key])
    probe = os.path.abspath(path)
    while not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    return shutil.disk_usage(probe).free


# --------------------------------------------------------------------------
# Semantic versions
# --------------------------------------------------------------------------

def parse_semver(text):
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z.\-]+))?", text or "")
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), m.group(4))


def semver_lt(a, b):
    pa, pb = parse_semver(a), parse_semver(b)
    if pa is None or pb is None:
        return False
    if pa[:3] != pb[:3]:
        return pa[:3] < pb[:3]
    # A pre-release sorts before the release.
    if pa[3] and not pb[3]:
        return True
    if pb[3] and not pa[3]:
        return False
    return (pa[3] or "") < (pb[3] or "")


# --------------------------------------------------------------------------
# Upgrader
# --------------------------------------------------------------------------

class Upgrader:
    def __init__(self, logger, db, root_dir, packages_dir, tool_dir, version,
                 settings=None, projects=None):
        self.logger = logger
        self.db = db
        self.root_dir = root_dir
        self.packages_dir = packages_dir
        self.tool_dir = tool_dir
        self.version = version
        self.runtime = container_ops.Runtime(logger, settings, root_dir)
        self.projects = projects or []
        self.changed_images = {}

    # -- helpers ---------------------------------------------------------
    def _has_docker(self):
        return shutil.which("docker") is not None

    def _docker(self, args):
        return self.runtime.run(args)

    def docker_root_dir(self):
        if not self._has_docker():
            return None
        res = self._docker(["info", "--format", "{{.DockerRootDir}}"])
        if res.return_code != 0:
            return None
        root = res.stdout.strip().splitlines()
        return root[-1].strip() if root else None

    def target_images(self):
        path = os.environ.get("APPCTL_IMAGE_VERSIONS_FILE")
        if path:
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError) as e:
                raise UpgradeError(f"Error: Unable to read image versions file '{path}': {e}")
            if not isinstance(data, dict):
                raise UpgradeError(f"Error: Image versions file '{path}' must contain an object.")
            return {str(k): str(v) for k, v in data.items()}
        return dict(DEFAULT_IMAGE_VERSIONS)

    # -- stages ----------------------------------------------------------
    def check_disk_space(self):
        paths = [self.root_dir]
        docker_root = self.docker_root_dir()
        if docker_root:
            paths.append(docker_root)
        for p in paths:
            if free_bytes(p) < MIN_FREE_BYTES:
                raise UpgradeError(DISK_ERROR)

    def compute_changed_images(self):
        changed = {}
        targets = self.target_images()
        for repo in sorted(targets):
            tag = targets[repo]
            ref = f"{repo}:{tag}"
            stored = self.db.get_option(IMAGE_OPTION_PREFIX + repo)
            present = self._has_docker() and \
                self._docker(["image", "inspect", ref]).return_code == 0
            if stored == tag and present:
                continue
            if present:
                # Already available locally; only the persisted state changes.
                changed[repo] = (tag, False)
            else:
                changed[repo] = (tag, True)
        self.changed_images = changed
        return changed

    def pull_images(self):
        for repo in sorted(self.changed_images):
            tag, needs_pull = self.changed_images[repo]
            if not needs_pull:
                continue
            ref = f"{repo}:{tag}"
            self.logger.log(f"Pulling image {ref}")
            ok = self._has_docker() and self._docker(["pull", ref]).return_code == 0
            if not ok:
                raise UpgradeError(f"Error: Unable to pull {ref}. Please check logs for more details.")

    # global containers -------------------------------------------------------
    def _global_targets(self):
        targets = []
        for repo in sorted(self.changed_images):
            name = GLOBAL_CONTAINER_PREFIX + repo.split("/")[-1]
            if self._has_docker() and self.runtime.container_status(name) is not None:
                targets.append((name, repo, self.changed_images[repo][0]))
        return targets

    def global_upgrade_steps(self):
        steps = []
        global_dir = os.path.join(self.root_dir, "services")
        self._global_done = self._global_targets()
        for name, repo, _tag in self._global_done:
            backup = name + "-backup"

            def stop(name=name):
                self._ok(["stop", name])

            def start(name=name):
                self._docker(["start", name])

            def rename(name=name, backup=backup):
                self._ok(["rename", name, backup])

            def unrename(name=name, backup=backup):
                self._docker(["rm", "-f", name])
                self._docker(["rename", backup, name])

            def create(name=name):
                service = name[len(GLOBAL_CONTAINER_PREFIX):]
                if not self.runtime.up(global_dir if os.path.isdir(global_dir) else None,
                                       [service]):
                    raise UpgradeError(f"Error: Unable to upgrade global container {name}.")

            def remove_new(name=name):
                self._docker(["rm", "-f", name])

            steps.append((f"stop {name}", stop, start))
            steps.append((f"backup {name}", rename, unrename))
            steps.append((f"create {name}", create, remove_new))
        return steps

    def _ok(self, args):
        res = self._docker(args)
        if res.return_code != 0:
            raise UpgradeError(f"Error: docker {' '.join(args)} failed.")
        return res

    # per-project containers -------------------------------------------------
    def project_images(self, project_dir):
        path = os.path.join(project_dir, container_ops.DEFAULT_COMPOSE)
        if not os.path.isfile(path):
            return set()
        images = set()
        try:
            import miniyaml
            with open(path, encoding="utf-8") as fh:
                data = miniyaml.loads(fh.read())
        except Exception:
            data = {}
        services = (data or {}).get("services") if isinstance(data, dict) else None
        if isinstance(services, dict):
            for svc in services.values():
                if isinstance(svc, dict) and svc.get("image"):
                    images.add(str(svc["image"]).split(":")[0])
        return images

    def project_upgrade_steps(self):
        steps = []
        changed = set(self.changed_images)
        for project in self.projects:
            pdir = project.get("site_fs_path") or project.get("path")
            if not pdir or not os.path.isdir(pdir):
                continue
            if not (self.project_images(pdir) & changed):
                continue
            name = project.get("name", pdir)

            def down(pdir=pdir):
                if self.runtime.compose(["down"], pdir).return_code != 0:
                    raise UpgradeError(f"Error: Unable to stop containers of {pdir}.")

            def up(pdir=pdir, name=name):
                if not self.runtime.up(pdir):
                    raise UpgradeError(f"Error: Unable to upgrade containers of {name}.")

            def restore(pdir=pdir):
                self.runtime.up(pdir)

            def remove(pdir=pdir):
                self.runtime.compose(["down"], pdir)

            steps.append((f"stop project {name}", down, restore))
            steps.append((f"start project {name}", up, remove))
        return steps

    # compose tool ------------------------------------------------------------
    def compose_version(self):
        try:
            cmd = self.runtime.compose_cmd()
        except container_ops.RuntimeMissing:
            return None
        res = runtime_support.run_process(cmd + ["version"], self.logger)
        if res.return_code != 0:
            return None
        return res.stdout.strip()

    def upgrade_compose_tool(self):
        """Replace a too-old standalone compose binary; never fatal."""
        current = self.compose_version()
        if current is None or not semver_lt(current, MIN_COMPOSE_VERSION):
            return
        binary = shutil.which("docker-compose")
        if not binary:
            return
        backup = binary + ".appctl-backup"
        try:
            shutil.copy2(binary, backup)
        except OSError as e:
            self.logger.warning(f"Unable to back up compose tool: {e}")
            return
        try:
            import platform
            import urllib.request
            url = COMPOSE_DOWNLOAD_URL.format(version=MIN_COMPOSE_VERSION,
                                              os=platform.system().lower(),
                                              arch=platform.machine())
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(binary))
            os.close(fd)
            urllib.request.urlretrieve(url, tmp)
            os.chmod(tmp, 0o755)
            os.replace(tmp, binary)
            new = self.compose_version()
            if new is None or semver_lt(new, MIN_COMPOSE_VERSION):
                raise RuntimeError("upgraded compose tool is not working")
            os.remove(backup)
        except Exception as e:
            self.logger.warning(f"Unable to upgrade compose tool: {e}")
            try:
                os.replace(backup, binary)
            except OSError as e2:
                self.logger.log(f"Unable to restore compose tool: {e2}")

    # finalization ------------------------------------------------------------
    def finalize(self):
        for repo in sorted(self.changed_images):
            self.db.update_option(IMAGE_OPTION_PREFIX + repo, self.changed_images[repo][0])
        self.db.update_option("version", self.version)
        if self._has_docker():
            for kind in ("image", "network"):
                try:
                    res = self._docker([kind, "prune", "-f", "--filter",
                                        f"label={container_ops.TOOL_LABEL}"])
                    if res.return_code != 0:
                        self.logger.log(f"Unable to prune old {kind}s.")
                except Exception as e:
                    self.logger.log(f"Unable to prune old {kind}s: {e}")

    # -- orchestration --------------------------------------------------------
    def run(self):
        self.check_disk_space()  # before any mutation
        self.upgrade_compose_tool()
        steps = RevertableSteps(self.logger)
        db_batch = MigrationBatch("db", self.db, self.logger, self.tool_dir, self.packages_dir)
        ct_batch = MigrationBatch("container", self.db, self.logger, self.tool_dir,
                                  self.packages_dir)
        steps.add("database migrations", db_batch.run, db_batch.rollback)
        steps.add("container migrations", ct_batch.run, ct_batch.rollback)
        steps.add("detect changed images", self.compute_changed_images)
        steps.add("pull images", self.pull_images)

        def global_and_projects():
            inner = RevertableSteps(self.logger)
            for name, up, down in self.global_upgrade_steps() + self.project_upgrade_steps():
                inner.add(name, up, down)
            inner.execute()
            self._container_steps = inner

        def undo_containers():
            inner = getattr(self, "_container_steps", None)
            if inner is not None:
                inner.done = list(inner.steps)
                inner.rollback()

        steps.add("upgrade containers", global_and_projects, undo_containers)
        steps.execute()
        # Remove backups of replaced global containers (cleanup only).
        for name, _repo, _tag in getattr(self, "_global_done", []):
            self._docker(["rm", "-f", name + "-backup"])
        self.finalize()


def run_upgrade(logger, db, **kwargs):
    """Run the upgrade; on failure print errors and raise UpgradeError."""
    up = Upgrader(logger, db, **kwargs)
    try:
        up.run()
    except UpgradeError as e:
        msg = str(e)
        if msg == DISK_ERROR:
            raise
        logger.error(msg)
        raise UpgradeError(OVERALL_ERROR) from e
    except Exception as e:
        logger.log(f"Upgrade failed: {e!r}")
        raise UpgradeError(OVERALL_ERROR) from e
