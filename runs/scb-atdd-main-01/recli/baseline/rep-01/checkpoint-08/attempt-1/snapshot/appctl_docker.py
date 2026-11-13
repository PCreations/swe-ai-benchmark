"""Container runtime, compose, volume and network operations for appctl."""

import glob
import os
import re
import shutil
import subprocess
import sys

import appctl_config
import appctl_output as out
import appctl_process

try:  # pragma: no cover - import guard
    import yaml as _yaml
except ImportError:  # pragma: no cover
    _yaml = None

RUNTIME_BIN = os.environ.get("APPCTL_CONTAINER_RUNTIME", "docker")
RUNTIME_MISSING = ("Container runtime is not installed. Please install the container "
                   "runtime to run AppCtl.")

LABEL_VENDOR = "org.label-schema.vendor=AppCtl"
LABEL_PREFIX = "io.appctl"

BASE_COMPOSE_NAMES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
OVERRIDE_COMPOSE_NAMES = ("compose.override.yaml", "compose.override.yml",
                          "docker-compose.override.yaml", "docker-compose.override.yml")
COMPOSE_EXTENSIONS = (".yml", ".yaml")


class DockerError(Exception):
    pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _error(msg):
    out.write_error(msg)
    sys.stdout.flush()
    raise SystemExit(1)


def runtime_installed():
    return shutil.which(RUNTIME_BIN) is not None


def ensure_runtime():
    if not runtime_installed():
        _error(RUNTIME_MISSING)


def _run(args, cwd=None):
    return appctl_process.run([RUNTIME_BIN] + list(args), cwd=cwd)


def _passthru(args, cwd=None, env=None):
    return appctl_process.run_success([RUNTIME_BIN] + list(args), cwd=cwd, env=env)


def is_platform_darwin():
    return sys.platform == "darwin"


def get_project_prefix(name):
    """Deterministic, compose-compatible prefix for project-scoped resource names."""
    prefix = re.sub(r"[^a-z0-9]", "", str(name).lower())
    return prefix or "appctl"


def truthy(value):
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(value)


# ---------------------------------------------------------------------------
# Compose files
# ---------------------------------------------------------------------------

def load_compose(path):
    """Return the parsed compose mapping, or None if the file isn't a compose file."""
    if not os.path.isfile(path) or not path.lower().endswith(COMPOSE_EXTENSIONS):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        if _yaml is not None:
            data = _yaml.safe_load(text)
        else:
            data = appctl_config._fallback_yaml(text)
    except Exception:  # noqa
        return None
    if not isinstance(data, dict):
        return None
    if not any(k in data for k in ("services", "version", "volumes", "networks", "name")):
        return None
    return data


def is_compose_file(path):
    return load_compose(path) is not None


def find_base_compose(project_dir):
    for name in BASE_COMPOSE_NAMES:
        p = os.path.join(project_dir, name)
        if is_compose_file(p):
            return p
    return None


def discover_overrides(project_dir):
    """Optional overrides from the runtime layout, in deterministic order."""
    found = []
    for name in OVERRIDE_COMPOSE_NAMES:
        p = os.path.join(project_dir, name)
        if is_compose_file(p):
            found.append(p)
    for d in (os.path.join(appctl_config.root_dir(), "services", "compose"),
              os.path.join(project_dir, ".appctl", "compose")):
        if os.path.isdir(d):
            for p in sorted(glob.glob(os.path.join(d, "*"))):
                if is_compose_file(p):
                    found.append(p)
    return found


def compose_files(project_dir, custom_compose=None):
    """Ordered list of compose files: base first, then overrides."""
    files = []
    base = find_base_compose(project_dir)
    if base:
        files.append(base)
    custom = custom_compose if isinstance(custom_compose, str) else None
    if custom and custom.strip():
        candidates = [os.path.expanduser(custom)]
        if not os.path.isabs(candidates[0]):
            candidates.append(os.path.join(project_dir, candidates[0]))
        path = next((c for c in candidates if os.path.isfile(c)), None)
        if path is None:
            out.warning("File: %s does not exist. Falling back to default compose file." % custom)
        elif is_compose_file(path):
            files.append(os.path.abspath(path))
    else:
        files.extend(f for f in discover_overrides(project_dir) if f not in files)
    return files


def _deep_merge(base, new):
    if isinstance(base, dict) and isinstance(new, dict):
        merged = dict(base)
        for k, v in new.items():
            merged[k] = _deep_merge(base[k], v) if k in base else v
        return merged
    return new


def merged_config(files):
    config = {}
    for f in files:
        data = load_compose(f)
        if data:
            config = _deep_merge(config, data)
    return config


def compose_args(files, project_name=None):
    args = ["compose"]
    if project_name:
        args += ["-p", get_project_prefix(project_name)]
    for f in files:
        args += ["-f", f]
    return args


def get_services(project_dir, custom_compose=None, files=None):
    if files is None:
        files = compose_files(project_dir, custom_compose)
    services = merged_config(files).get("services") or {}
    return [str(s) for s in services] if isinstance(services, dict) else []


def service_exists(service, project_dir, custom_compose=None):
    return str(service) in get_services(project_dir, custom_compose)


# ---------------------------------------------------------------------------
# Containers
# ---------------------------------------------------------------------------

def container_status(container):
    """Return 'running', 'exited' or False when the container is missing."""
    ensure_runtime()
    res = _run(["inspect", "-f", "{{.State.Running}}", container])
    if res.return_code != 0:
        return False
    return "running" if res.stdout.strip() == "true" else "exited"


def boot_container(container, command=None):
    status = container_status(container)
    if status == "exited":
        return start_container(container)
    if status == "running":
        return True
    if command:
        return appctl_process.run_success(command)
    return create_container(container)


def create_container(container, image=None, args=None):
    run_args = ["run", "-d", "--name", container, "--label", LABEL_VENDOR]
    run_args += list(args or [])
    run_args.append(image or container)
    return _passthru(run_args)


def start_container(container):
    return _run(["start", container]).success


def stop_container(container):
    return _run(["stop", container]).success


def restart_container(container):
    return _run(["restart", container]).success


# ---------------------------------------------------------------------------
# Compose up / down / exec
# ---------------------------------------------------------------------------

def compose_up(project_dir, services=None, custom_compose=None, project_name=None):
    files = compose_files(project_dir, custom_compose)
    args = compose_args(files, project_name) + ["up", "-d"]
    if services:
        args += [str(s) for s in services]
    return _passthru(args, cwd=project_dir)


def compose_down(project_dir, custom_compose=None, project_name=None):
    files = compose_files(project_dir, custom_compose)
    args = compose_args(files, project_name) + ["down", "-v", "--remove-orphans"]
    return _passthru(args, cwd=project_dir)


def compose_exec(project_dir, service, command, user=None, shell="bash",
                 shell_wrapper=False, skip_tty=False, custom_compose=None,
                 project_name=None):
    files = compose_files(project_dir, custom_compose)
    args = compose_args(files, project_name) + ["exec"]
    if truthy(skip_tty) or not sys.stdout.isatty():
        args.append("-T")
    if user:
        args += ["--user", str(user)]
    args.append(service)
    if shell_wrapper:
        args += [shell, "-c", command if isinstance(command, str) else " ".join(command)]
    elif isinstance(command, str):
        args += [shell, "-c", command]
    else:
        args += list(command)
    return _passthru(args, cwd=project_dir)


# ---------------------------------------------------------------------------
# Volumes
# ---------------------------------------------------------------------------

def volume_name(project_name, name):
    return "%s_%s" % (get_project_prefix(project_name), name)


def volume_exists(name):
    return _run(["volume", "inspect", name]).return_code == 0


def create_volumes(project_name, volumes, symlink_root=None):
    """Create persistent volumes for a project; returns names created."""
    created = []
    for vol in volumes:
        if truthy(vol.get("skip_volume")):
            continue
        name = volume_name(project_name, vol["name"])
        if volume_exists(name):
            continue
        res = _run(["volume", "create",
                    "--label", LABEL_VENDOR,
                    "--label", "%s.site=%s" % (LABEL_PREFIX, project_name),
                    "--label", "%s.volume=%s" % (LABEL_PREFIX, vol["name"]),
                    name])
        if not res.success:
            raise DockerError("Unable to create volume %s." % name)
        created.append(name)
        if symlink_root and not is_platform_darwin() and vol.get("path_to_symlink"):
            src = _volume_mountpoint(name)
            dest = vol["path_to_symlink"]
            if src and not os.path.lexists(dest):
                parent = os.path.dirname(dest)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                try:
                    os.symlink(src, dest)
                except OSError:
                    pass
    return created


def _volume_mountpoint(name):
    res = _run(["volume", "inspect", "-f", "{{.Mountpoint}}", name])
    return res.stdout.strip() if res.success else None


def get_volumes_mount(volumes, project_name=None):
    """Compose mount entries for the current platform."""
    darwin = is_platform_darwin()
    mounts = []
    for vol in volumes:
        if darwin and truthy(vol.get("skip_darwin")):
            continue
        if not darwin and truthy(vol.get("skip_linux")):
            continue
        name = vol.get("name")
        if darwin and vol.get("host_path"):
            source = vol["host_path"]
        elif project_name and name:
            source = volume_name(project_name, name) if not truthy(vol.get("skip_volume")) else name
        else:
            source = name
        mounts.append("%s:%s" % (source, vol["path_to_mount"]))
    return mounts


# ---------------------------------------------------------------------------
# Networks
# ---------------------------------------------------------------------------

def create_network(name, project_name=None):
    args = ["network", "create", "--label", LABEL_VENDOR]
    if project_name:
        args += ["--label", "%s.site=%s" % (LABEL_PREFIX, project_name)]
    return _run(args + [name]).success


def connect_network(name, container):
    if _run(["network", "connect", name, container]).success:
        out.success("Site connected to %s." % container)
        return True
    raise DockerError("There was some error connecting to %s." % container)


def disconnect_network(name, container):
    if _run(["network", "disconnect", name, container]).success:
        out.info("[%s] Disconnected from Docker network of %s" % (name, container))
        return True
    out.warning("Error in disconnecting from Docker network of %s" % container)
    return False


def rm_network(name):
    return _run(["network", "rm", name]).success


def network_exists(name):
    return _run(["network", "inspect", name]).return_code == 0
