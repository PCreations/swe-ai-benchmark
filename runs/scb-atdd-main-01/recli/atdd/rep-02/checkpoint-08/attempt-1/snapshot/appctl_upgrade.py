"""Version upgrade orchestration for appctl.

Flow (all mutating steps are revertable and share one rollback stack):

1. disk space check (no mutation before it succeeds)
2. database migrations         (type ``db``)
3. custom container migrations (type ``container``)
4. sequential image pulls for changed images
5. compose tool auto-upgrade
6. global container upgrade
7. per-project container upgrade
8. finalization: persist image versions + tool version, prune (non fatal)
"""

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
from appctl_output import OUT
from appctl_process import proc_run

GIB = 1024 ** 3
MIN_DISK_BYTES = 5 * GIB
MIN_COMPOSE_VERSION = "2.0.0"
TOOL_SOURCE = "appctl"
TOOL_LABEL = "org.appctl"
GLOBAL_LABEL = "org.appctl.global"
IMG_PREFIX = "img_version:"
OVERALL_ERR = "Error: There was some error while migrating. Please check logs."
DISK_ERR = "Error: Minimum 5GB disk space is required to upgrade appctl."
HERE = os.path.dirname(os.path.abspath(__file__))


class UpgradeError(Exception):
    def __init__(self, message=None):
        super().__init__(message or "")
        self.message = message


# ---------------------------------------------------------------------------
# Revertable multi-step runner
# ---------------------------------------------------------------------------

class RevertableSteps:
    """Execute steps; on failure undo completed ones in reverse order."""

    def __init__(self):
        self.done = []  # list of (name, undo)

    def add(self, name, do, undo=None):
        do()
        self.done.append((name, undo))

    def record(self, name, undo=None):
        self.done.append((name, undo))

    def rollback(self):
        while self.done:
            name, undo = self.done.pop()
            if undo is None:
                continue
            try:
                undo()
            except Exception as e:  # noqa: BLE001 - log and continue
                OUT.log("Rollback of '%s' failed: %s" % (name, _err(e)))
                OUT.log(traceback.format_exc().rstrip())

    def commit(self):
        self.done = []


def _err(e):
    return str(e) or e.__class__.__name__


# ---------------------------------------------------------------------------
# Docker helpers (lazy runtime lookup, never raise)
# ---------------------------------------------------------------------------

def _docker_bin():
    import appctl_system
    return appctl_system.runtime_path()


def _docker(args):
    binary = _docker_bin()
    if not binary:
        return None
    return proc_run([binary] + list(args))


def _compose_prefix():
    legacy = shutil.which("docker-compose")
    if legacy:
        return [legacy]
    binary = _docker_bin()
    return [binary, "compose"] if binary else None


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
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def _env_bytes(name):
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return None
    try:
        return int(v.strip())
    except ValueError:
        return None


def runtime_data_root():
    r = _docker(["info", "--format", "{{.DockerRootDir}}"])
    if r is None or r.return_code != 0:
        return None
    root = r.stdout.strip().splitlines()
    return root[0].strip() if root and root[0].strip() else None


def check_disk_space():
    root_free = _env_bytes("APPCTL_DISK_FREE_ROOT_BYTES")
    if root_free is None:
        root_free = _free_bytes(appctl_config.root_dir())
    if root_free is not None and root_free < MIN_DISK_BYTES:
        raise UpgradeError(DISK_ERR)
    rt_free = _env_bytes("APPCTL_DISK_FREE_RUNTIME_BYTES")
    if rt_free is None:
        data_root = runtime_data_root()
        if data_root:
            rt_free = _free_bytes(data_root)
    if rt_free is not None and rt_free < MIN_DISK_BYTES:
        raise UpgradeError(DISK_ERR)


# ---------------------------------------------------------------------------
# Sources (tool + extensions)
# ---------------------------------------------------------------------------

def sources():
    """Return [(source name, directory)] in deterministic order."""
    result = [(TOOL_SOURCE, HERE)]
    pkgs = appctl_config.packages_dir()
    try:
        names = sorted(os.listdir(pkgs))
    except OSError:
        names = []
    for name in names:
        d = os.path.join(pkgs, name)
        if os.path.isdir(d) and name != TOOL_SOURCE:
            result.append((name, d))
    return result


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------

class Migration:
    def __init__(self, source, stem, path, mtype):
        self.source = source
        self.stem = stem
        self.path = path
        self.mtype = mtype
        self.module = None

    @property
    def ident(self):
        return "%s/%s" % (self.source, self.stem)

    def load(self):
        if not os.path.isfile(self.path):
            raise UpgradeError("Error: Migration file not found: %s"
                               % self.path)
        modname = "appctl_migration_%s_%s_%s" % (
            self.mtype, re.sub(r"\W", "_", self.source),
            re.sub(r"\W", "_", self.stem))
        spec = importlib.util.spec_from_file_location(modname, self.path)
        if spec is None or spec.loader is None:
            raise UpgradeError("Error: Unable to load migration: %s"
                               % self.path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if not callable(getattr(module, "up", None)):
            raise UpgradeError("Error: Migration %s does not define up()."
                               % self.path)
        self.module = module
        return module

    def down_func(self):
        fn = getattr(self.module, "down", None) if self.module else None
        return fn if callable(fn) else None


def discover_migrations(mtype, db):
    done = set(db.get_migrations(mtype))
    found = []
    for source, directory in sources():
        mdir = os.path.join(directory, "migrations", mtype)
        try:
            entries = os.listdir(mdir)
        except OSError:
            continue
        for entry in entries:
            if not entry.endswith(".py") or entry.startswith("_"):
                continue
            stem = entry[:-3]
            m = Migration(source, stem, os.path.join(mdir, entry), mtype)
            if m.ident in done:
                continue
            found.append(m)
    found.sort(key=lambda m: (m.stem, m.source))
    return found


def run_migrations(mtype, db, steps):
    for m in discover_migrations(mtype, db):
        OUT.log("Running %s migration: %s" % (mtype, m.ident))
        try:
            m.load()
            m.module.up()
        except UpgradeError:
            raise
        except Exception as e:  # noqa: BLE001
            OUT.log(traceback.format_exc().rstrip())
            raise UpgradeError("Error: Migration %s failed: %s"
                               % (m.ident, _err(e)))
        down = m.down_func()
        steps.record("migration %s" % m.ident, down)
        steps.add("record %s" % m.ident,
                  lambda m=m: db.add_migration(m.ident, m.mtype),
                  lambda m=m: db.remove_migration(m.ident, m.mtype))


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def target_images():
    targets = {}
    for _, directory in sources():
        path = os.path.join(directory, "img-versions.json")
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            raise UpgradeError("Error: Unable to read %s: %s" % (path, e))
        if not isinstance(data, dict):
            continue
        for image, tag in data.items():
            targets.setdefault(str(image), str(tag))
    return targets


def changed_images(db):
    changed = {}
    for image, tag in sorted(target_images().items()):
        stored = db.get_option(IMG_PREFIX + image)
        if stored is False or stored != tag:  # exact string comparison
            changed[image] = tag
    return changed


def pull_images(changed):
    for image in sorted(changed):
        ref = "%s:%s" % (image, changed[image])
        OUT.log("Pulling image %s" % ref)
        r = _docker(["pull", ref])
        if r is None or r.return_code != 0:
            if r is not None and r.stderr:
                OUT.log(r.stderr.rstrip())
            raise UpgradeError("Error: Unable to pull %s. Please check logs "
                               "for more details." % image)


# ---------------------------------------------------------------------------
# Compose tool
# ---------------------------------------------------------------------------

def parse_semver(text):
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(text or ""))
    if not m:
        return None
    return tuple(int(g or 0) for g in m.groups())


def compose_version():
    prefix = _compose_prefix()
    if not prefix:
        return None
    r = proc_run(prefix + ["version", "--short"])
    if r.return_code != 0:
        return None
    return parse_semver(r.stdout)


def upgrade_compose(steps):
    current = compose_version()
    minimum = parse_semver(MIN_COMPOSE_VERSION)
    if current is None or current >= minimum:
        return
    legacy = shutil.which("docker-compose")
    url = os.environ.get("APPCTL_COMPOSE_DOWNLOAD_URL")
    if not legacy or not url:
        OUT.warning("Compose version %s is below the minimum %s. Keeping "
                    "the installed version." % (".".join(map(str, current)),
                                                MIN_COMPOSE_VERSION))
        return
    backup = legacy + ".appctl-backup"
    try:
        import urllib.request
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(legacy))
        os.close(fd)
        urllib.request.urlretrieve(url, tmp)
        os.chmod(tmp, os.stat(tmp).st_mode | stat.S_IXUSR | stat.S_IXGRP
                 | stat.S_IXOTH)
        r = proc_run([tmp, "version", "--short"])
        new = parse_semver(r.stdout) if r.return_code == 0 else None
        if new is None or new < minimum:
            os.unlink(tmp)
            raise RuntimeError("downloaded compose binary is not usable")
        shutil.copy2(legacy, backup)
        os.replace(tmp, legacy)
    except Exception as e:  # noqa: BLE001 - keep previous working tool
        if os.path.exists(backup):
            os.replace(backup, legacy)
        OUT.warning("Unable to upgrade compose tool: %s. Keeping the "
                    "installed version." % _err(e))
        return

    def undo():
        if os.path.exists(backup):
            os.replace(backup, legacy)

    steps.record("compose upgrade", undo)
    steps.cleanup.append(lambda: os.path.exists(backup) and os.unlink(backup))


# ---------------------------------------------------------------------------
# Containers
# ---------------------------------------------------------------------------

def _image_name(ref):
    ref = str(ref)
    if "@" in ref:
        ref = ref.split("@", 1)[0]
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        ref = ref[: len(ref) - len(last)] + last.split(":", 1)[0]
    return ref


def global_compose_file():
    return os.path.join(appctl_config.root_dir(), "services",
                        "docker-compose.yml")


def global_containers():
    r = _docker(["ps", "-a", "--filter", "label=%s" % GLOBAL_LABEL,
                 "--format",
                 '{{.Names}}\t{{.Image}}\t'
                 '{{.Label "com.docker.compose.service"}}'])
    if r is None or r.return_code != 0:
        return []
    result = []
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].strip():
            service = parts[2].strip() if len(parts) > 2 else ""
            result.append((parts[0].strip(), parts[1].strip(),
                           service or parts[0].strip()))
    return sorted(result)


def _check(r, what):
    if r is None or r.return_code != 0:
        raise UpgradeError("Error: Unable to %s." % what)


def upgrade_global_containers(changed, steps):
    containers = [c for c in global_containers()
                  if _image_name(c[1]) in changed]
    compose_file = global_compose_file()
    prefix = _compose_prefix()
    if not containers or not prefix or not os.path.isfile(compose_file):
        return
    for name, _, service in containers:
        backup = "%s-appctl-backup" % name
        steps.add("stop %s" % name,
                  lambda n=name: _check(_docker(["stop", n]), "stop " + n),
                  lambda n=name: _docker(["start", n]))
        steps.add("rename %s" % name,
                  lambda n=name, b=backup: _check(_docker(["rename", n, b]),
                                                  "rename " + n),
                  lambda n=name, b=backup: _docker(["rename", b, n]))
        steps.add("create %s" % name,
                  lambda s=service: _check(
                      proc_run(prefix + ["-f", compose_file, "up", "-d",
                                         "--no-deps", s]),
                      "start service " + s),
                  lambda n=name: _docker(["rm", "-f", n]))
        steps.cleanup.append(lambda b=backup: _docker(["rm", "-f", b]))


def projects(db):
    """Projects recorded in the database (``sites`` table when present)."""
    db.connect()
    try:
        cols = [r[1] for r in db.conn.execute("PRAGMA table_info(sites)")]
    except Exception:  # noqa: BLE001
        return []
    if not cols:
        return []
    path_col = next((c for c in ("site_fs_path", "fs_path", "path")
                     if c in cols), None)
    if path_col is None:
        return []
    rows = db.conn.execute("SELECT %s FROM sites ORDER BY %s"
                           % (path_col, path_col)).fetchall()
    return [r[0] for r in rows if r[0]]


def project_images(project_dir):
    import appctl_docker
    prefix = _compose_prefix()
    if not prefix or not appctl_docker.base_compose_file(project_dir):
        return set()
    r = proc_run(prefix + ["config", "--images"], cwd=project_dir)
    if r.return_code != 0:
        return set()
    return {_image_name(l.strip()) for l in r.stdout.splitlines()
            if l.strip()}


def upgrade_projects(changed, db, steps):
    prefix = _compose_prefix()
    if not prefix:
        return
    for project_dir in projects(db):
        if not os.path.isdir(project_dir):
            continue
        if not (project_images(project_dir) & set(changed)):
            continue  # nothing changed for this project
        steps.add("stop project %s" % project_dir,
                  lambda d=project_dir: _check(
                      proc_run(prefix + ["stop"], cwd=d), "stop " + d),
                  lambda d=project_dir: proc_run(prefix + ["start"], cwd=d))
        steps.add("recreate project %s" % project_dir,
                  lambda d=project_dir: _check(
                      proc_run(prefix + ["up", "-d"], cwd=d),
                      "recreate " + d),
                  lambda d=project_dir: proc_run(
                      prefix + ["up", "-d", "--force-recreate"], cwd=d))


# ---------------------------------------------------------------------------
# Finalization
# ---------------------------------------------------------------------------

def prune():
    for args in (["image", "prune", "-af", "--filter",
                  "label=%s" % TOOL_LABEL],
                 ["network", "prune", "-f", "--filter",
                  "label=%s" % TOOL_LABEL]):
        try:
            r = _docker(args)
            if r is not None and r.return_code != 0:
                OUT.log("Cleanup '%s' failed: %s"
                        % (" ".join(args), r.stderr.strip()))
        except Exception as e:  # noqa: BLE001 - cleanup only
            OUT.log("Cleanup failed: %s" % _err(e))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def first_run(db, version):
    """Create the store, run all pending migrations, persist the version."""
    steps = RevertableSteps()
    try:
        run_migrations("db", db, steps)
        run_migrations("container", db, steps)
        db.set_option("version", version)
    except Exception as e:  # noqa: BLE001
        steps.rollback()
        msg = e.message if isinstance(e, UpgradeError) else \
            "Error: %s" % _err(e)
        if msg and msg != OVERALL_ERR:
            OUT.error_text(msg)
        raise UpgradeError(OVERALL_ERR)
    steps.commit()


def maybe_upgrade(db, version, force=False):
    """Run the upgrade when the stored tool version differs."""
    stored = db.get_option("version")
    if stored is False:
        first_run(db, version)  # fresh install
        return
    if stored == version and not force:
        return
    check_disk_space()
    steps = RevertableSteps()
    steps.cleanup = []
    try:
        run_migrations("db", db, steps)
        run_migrations("container", db, steps)
        changed = changed_images(db)
        pull_images(changed)
        upgrade_compose(steps)
        upgrade_global_containers(changed, steps)
        upgrade_projects(changed, db, steps)
        old_imgs = {i: db.get_option(IMG_PREFIX + i) for i in changed}

        def restore_imgs():
            for image, old in old_imgs.items():
                if old is False:
                    db.conn.execute("DELETE FROM options WHERE key = ?",
                                    (IMG_PREFIX + image,))
                    db.conn.commit()
                else:
                    db.set_option(IMG_PREFIX + image, old)

        steps.add("image versions",
                  lambda: [db.set_option(IMG_PREFIX + i, t)
                           for i, t in sorted(changed.items())],
                  restore_imgs)
        steps.add("tool version", lambda: db.set_option("version", version),
                  lambda: db.set_option("version", stored))
    except Exception as e:  # noqa: BLE001
        msg = e.message if isinstance(e, UpgradeError) else None
        if msg is None:
            msg = getattr(e, "message", None) or None
            OUT.log(traceback.format_exc().rstrip())
            if msg is None:
                msg = "Error: %s" % _err(e)
        steps.rollback()
        if msg and msg != OVERALL_ERR:
            OUT.error_text(msg)
        raise UpgradeError(OVERALL_ERR)
    steps.commit()
    for fn in steps.cleanup:
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - cleanup only
            OUT.log("Cleanup failed: %s" % _err(e))
    prune()
