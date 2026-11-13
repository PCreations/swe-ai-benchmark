"""Container runtime, compose, volume and network integration for appctl."""

import hashlib
import os
import re
import shutil
import subprocess
import sys

from appctl_output import OUT, OutputError
from appctl_process import proc_run

TOOL_LABEL = "org.appctl"
PROJECT_LABEL = "org.appctl.project"
COMPOSE_NAMES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml",
                 "compose.yaml")
COMPOSE_EXTS = (".yml", ".yaml")
RUNTIME_MISSING = ("Error: Container runtime is not installed. Please install "
                   "the container runtime to run AppCtl.")


class DockerError(OutputError):
    pass


# ---------------------------------------------------------------------------
# Runtime discovery
# ---------------------------------------------------------------------------

def runtime_binary():
    import appctl_system
    return appctl_system.runtime_path()


def ensure_runtime():
    if not runtime_binary():
        raise DockerError(RUNTIME_MISSING)


def compose_command():
    """Return the argv prefix used to invoke compose."""
    ensure_runtime()
    legacy = shutil.which("docker-compose")
    if legacy:
        return [legacy]
    return [runtime_binary(), "compose"]


def _config_value(key, config=None):
    if config is None:
        mod = sys.modules.get("appctl") or sys.modules.get("__main__")
        config = getattr(mod, "CONFIG", None)
    if config is None:
        return None
    values = getattr(config, "values", config)
    return values.get(key) if isinstance(values, dict) else None


def _truthy(v):
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


# ---------------------------------------------------------------------------
# Compose file merging
# ---------------------------------------------------------------------------

def is_compose_file(path):
    return os.path.isfile(path) and \
        os.path.splitext(path)[1].lower() in COMPOSE_EXTS


def base_compose_file(project_dir):
    for name in COMPOSE_NAMES:
        p = os.path.join(project_dir, name)
        if os.path.isfile(p):
            return p
    return None


def discovered_overrides(project_dir):
    """Optional overrides from the runtime layout, in sorted order."""
    d = os.path.join(project_dir, "compose.d")
    if not os.path.isdir(d):
        return []
    return [os.path.join(d, n) for n in sorted(os.listdir(d))
            if is_compose_file(os.path.join(d, n))]


def compose_files(project_dir=None, config=None):
    project_dir = os.path.abspath(project_dir or os.getcwd())
    files = []
    base = base_compose_file(project_dir)
    if base:
        files.append(base)
    custom = _config_value("custom-compose", config)
    if custom is not None and custom is not False and str(custom).strip():
        path = os.path.expanduser(str(custom).strip())
        if not os.path.isabs(path):
            path = os.path.join(project_dir, path)
        if not os.path.isfile(path):
            OUT.warning("File: %s does not exist. Falling back to default "
                        "compose file." % str(custom).strip())
        elif is_compose_file(path):
            files.append(path)
    else:
        files.extend(discovered_overrides(project_dir))
    return files


def compose_args(project_dir=None, config=None):
    args = []
    for f in compose_files(project_dir, config):
        args += ["-f", f]
    return args


def compose(args, project_dir=None, config=None, capture=True):
    project_dir = os.path.abspath(project_dir or os.getcwd())
    cmd = compose_command() + compose_args(project_dir, config) + list(args)
    if capture:
        return proc_run(cmd, cwd=project_dir)
    return subprocess.call(cmd, cwd=project_dir)


def config_services(project_dir=None, config=None):
    r = compose(["config", "--services"], project_dir, config)
    if r.return_code != 0:
        raise DockerError("Error: Unable to read compose configuration.\n%s"
                          % r.stderr.strip())
    return [l.strip() for l in r.stdout.splitlines() if l.strip()]


def service_exists(service, project_dir=None, config=None):
    return service in config_services(project_dir, config)


def compose_up(project_dir=None, services=None, config=None):
    r = compose(["up", "-d"] + list(services or []), project_dir, config)
    return r.return_code == 0


def compose_down(project_dir=None, config=None):
    r = compose(["down", "-v", "--remove-orphans"], project_dir, config)
    return r.return_code == 0


def exec_command(service, command, project_dir=None, user=None, shell="sh",
                 shell_wrapper=False, tty=None, config=None):
    args = ["exec"]
    skip_tty = _truthy(_config_value("skip-tty", config))
    if skip_tty or tty is False:
        args.append("-T")
    if user:
        args += ["--user", str(user)]
    args.append(service)
    if shell_wrapper:
        args += [shell, "-c", command if isinstance(command, str)
                 else " ".join(command)]
    elif isinstance(command, str):
        args += command.split()
    else:
        args += list(command)
    return compose(args, project_dir, config, capture=False)


# ---------------------------------------------------------------------------
# Containers
# ---------------------------------------------------------------------------

def _docker(args):
    ensure_runtime()
    return proc_run([runtime_binary()] + list(args))


def container_status(name):
    """Return 'running', 'exited' or None when missing."""
    r = _docker(["inspect", "-f", "{{.State.Status}}", name])
    if r.return_code != 0:
        return None
    status = r.stdout.strip().lower()
    if status == "running":
        return "running"
    return "exited" if status else None


def start_container(name):
    return _docker(["start", name]).return_code == 0


def stop_container(name):
    return _docker(["stop", name]).return_code == 0


def restart_container(name):
    return _docker(["restart", name]).return_code == 0


def boot_container(name, project_dir=None, create=None, config=None):
    status = container_status(name)
    if status == "running":
        return True
    if status == "exited":
        return start_container(name)
    if create is not None:
        return create()
    return compose_up(project_dir, config=config)


# ---------------------------------------------------------------------------
# Naming
# ---------------------------------------------------------------------------

def project_prefix(project):
    slug = re.sub(r"[^a-z0-9]", "", str(project).lower())
    if not slug:
        slug = hashlib.sha1(str(project).encode()).hexdigest()[:8]
    return slug


def volume_name(project, name):
    return "%s_%s" % (project_prefix(project), name)


def network_name(project):
    return "%s_network" % project_prefix(project)


# ---------------------------------------------------------------------------
# Volumes
# ---------------------------------------------------------------------------

def volume_exists(name):
    return _docker(["volume", "inspect", name]).return_code == 0


def create_volumes(project, volumes, symlink_dir=None):
    created = []
    for vol in volumes:
        if _truthy(vol.get("skip_volume")):
            continue
        name = volume_name(project, vol["name"])
        if volume_exists(name):
            continue
        r = _docker(["volume", "create", "--label", TOOL_LABEL,
                     "--label", "%s=%s" % (PROJECT_LABEL, project), name])
        if r.return_code != 0:
            raise DockerError("Error: Unable to create volume %s." % name)
        created.append(name)
        if symlink_dir and sys.platform.startswith("linux"):
            mp = _docker(["volume", "inspect", "-f", "{{.Mountpoint}}", name])
            src = mp.stdout.strip()
            dest = os.path.join(symlink_dir, vol["name"])
            if src and not os.path.lexists(dest):
                try:
                    os.makedirs(symlink_dir, exist_ok=True)
                    os.symlink(src, dest)
                except OSError:
                    pass
    return created


def volume_mounts(project, volumes, platform=None):
    platform = platform or sys.platform
    mounts = []
    for vol in volumes:
        if platform == "darwin" and _truthy(vol.get("skip_darwin")):
            continue
        if platform.startswith("linux") and _truthy(vol.get("skip_linux")):
            continue
        mounts.append("%s:%s" % (volume_name(project, vol["name"]),
                                 vol["path"]))
    return mounts


# ---------------------------------------------------------------------------
# Networks
# ---------------------------------------------------------------------------

def create_network(project):
    name = network_name(project)
    if network_exists(name):
        return True
    return _docker(["network", "create", "--label", TOOL_LABEL,
                    "--label", "%s=%s" % (PROJECT_LABEL, project),
                    name]).return_code == 0


def connect_network(network, container):
    r = _docker(["network", "connect", network, container])
    if r.return_code != 0:
        raise DockerError("There was some error connecting to %s." % container)
    OUT.success("Site connected to %s." % container)
    return True


def disconnect_network(network, container):
    r = _docker(["network", "disconnect", network, container])
    if r.return_code != 0:
        OUT.warning("Error in disconnecting from Docker network of %s"
                    % container)
        return False
    OUT.log("[%s] Disconnected from Docker network of %s"
            % (network, container))
    return True


def remove_network(name):
    return _docker(["network", "rm", name]).return_code == 0


def network_exists(name):
    return _docker(["network", "inspect", name]).return_code == 0
