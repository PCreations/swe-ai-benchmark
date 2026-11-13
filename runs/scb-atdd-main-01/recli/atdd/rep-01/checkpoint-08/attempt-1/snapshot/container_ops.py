"""Container runtime integration: compose merging, containers, volumes, networks.

All operations shell out to the container runtime (``docker`` /
``docker compose`` or ``docker-compose``) through ``runtime_support``.
"""
import hashlib
import os
import shutil
import sys

import runtime_support

TOOL_LABEL = "org.appctl"
PROJECT_LABEL = "org.appctl.project"
COMPOSE_EXTENSIONS = (".yml", ".yaml")
DEFAULT_COMPOSE = "docker-compose.yml"
OVERRIDE_DIR = "compose"  # inside the tool root dir: discovered overrides
NOT_INSTALLED = ("Error: Container runtime is not installed. "
                 "Please install the container runtime to run AppCtl.")


RUNTIME_ENV_VARS = ("APPCTL_RUNTIME_BIN", "APPCTL_RUNTIME_BIN_USED")
RUNTIME_FALLBACK = "docker"
RUNTIME_SYSTEM_DEFAULTS = ("/usr/local/bin/docker", "/usr/bin/docker",
                           "/opt/homebrew/bin/docker")


def resolve_runtime_bin():
    """Resolve the container runtime binary with deterministic precedence.

    1. ``APPCTL_RUNTIME_BIN`` then ``APPCTL_RUNTIME_BIN_USED``
    2. system defaults (``PATH`` lookup, then well-known install locations)
    3. the fallback command name
    """
    for var in RUNTIME_ENV_VARS:
        value = os.environ.get(var)
        if value:
            return value
    found = shutil.which(RUNTIME_FALLBACK)
    if found:
        return found
    for candidate in RUNTIME_SYSTEM_DEFAULTS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return RUNTIME_FALLBACK


def runtime_available():
    path = resolve_runtime_bin()
    if os.sep in path:
        return os.path.isfile(path) and os.access(path, os.X_OK)
    return shutil.which(path) is not None


class ContainerError(Exception):
    pass


class RuntimeMissing(ContainerError):
    pass


def is_compose_file(path):
    return os.path.isfile(path) and path.lower().endswith(COMPOSE_EXTENSIONS)


class Runtime:
    def __init__(self, logger, settings=None, root_dir=None):
        self.logger = logger
        self.settings = settings or {}
        self.root_dir = root_dir

    # -- low level ---------------------------------------------------------
    def docker_bin(self):
        if not runtime_available():
            raise RuntimeMissing(NOT_INSTALLED)
        path = resolve_runtime_bin()
        return path if os.sep in path else shutil.which(path)

    def compose_cmd(self):
        legacy = shutil.which("docker-compose")
        if legacy:
            return [legacy]
        return [self.docker_bin(), "compose"]

    def run(self, args, cwd=None):
        return runtime_support.run_process([self.docker_bin()] + list(args), self.logger, cwd=cwd)

    # -- compose merging ---------------------------------------------------
    def compose_files(self, project_dir=None):
        """Return the ordered list of compose files: base first, then overrides."""
        project_dir = os.path.abspath(project_dir or os.getcwd())
        files = []
        base = os.path.join(project_dir, DEFAULT_COMPOSE)
        if is_compose_file(base):
            files.append(base)
        custom = self.settings.get("custom-compose")
        if custom not in (None, "", False):
            custom = os.path.abspath(os.path.expanduser(str(custom)))
            if os.path.exists(custom):
                if is_compose_file(custom):
                    files.append(custom)
            else:
                self.logger.warning(f"File: {custom} does not exist. "
                                    "Falling back to default compose file.")
        else:
            for path in self.discovered_overrides(project_dir):
                if path not in files:
                    files.append(path)
        return files

    def discovered_overrides(self, project_dir):
        found = []
        local = os.path.join(project_dir, "docker-compose.override.yml")
        if is_compose_file(local):
            found.append(local)
        if self.root_dir:
            d = os.path.join(self.root_dir, OVERRIDE_DIR)
            if os.path.isdir(d):
                for name in sorted(os.listdir(d)):
                    p = os.path.join(d, name)
                    if is_compose_file(p):
                        found.append(p)
        return found

    def compose_args(self, project_dir=None):
        args = []
        for f in self.compose_files(project_dir):
            args += ["-f", f]
        return args

    def compose(self, args, project_dir=None):
        project_dir = os.path.abspath(project_dir or os.getcwd())
        cmd = self.compose_cmd() + self.compose_args(project_dir) + list(args)
        return runtime_support.run_process(cmd, self.logger, cwd=project_dir)

    # -- services ----------------------------------------------------------
    def services(self, project_dir=None):
        res = self.compose(["config", "--services"], project_dir)
        if res.return_code != 0:
            raise ContainerError("Error: " + (res.stderr.strip() or "Unable to read compose configuration."))
        return [l.strip() for l in res.stdout.splitlines() if l.strip()]

    def service_exists(self, service, project_dir=None):
        return service in self.services(project_dir)

    def up(self, project_dir=None, services=None):
        args = ["up", "-d"] + list(services or [])
        return self.compose(args, project_dir).return_code == 0

    def down(self, project_dir=None):
        return self.compose(["down", "-v", "--remove-orphans"], project_dir).return_code == 0

    def exec_args(self, service, command, user=None, shell="sh", shell_wrapper=False, tty=None):
        args = ["exec"]
        skip_tty = self.settings.get("skip-tty")
        if skip_tty in (True, 1) or str(skip_tty).lower() in ("1", "true", "yes", "on"):
            args.append("-T")
        elif tty is False or not sys.stdout.isatty():
            args.append("-T")
        if user:
            args += ["--user", user]
        args.append(service)
        if shell_wrapper:
            args += [shell, "-c", command if isinstance(command, str) else " ".join(command)]
        else:
            args += [command] if isinstance(command, str) else list(command)
        return args

    def exec(self, service, command, project_dir=None, **kwargs):
        return self.compose(self.exec_args(service, command, **kwargs), project_dir)

    # -- containers --------------------------------------------------------
    def container_status(self, name):
        res = self.run(["inspect", "-f", "{{.State.Running}}", name])
        if res.return_code != 0:
            return None
        return "running" if res.stdout.strip() == "true" else "exited"

    def boot_container(self, name, project_dir=None):
        status = self.container_status(name)
        if status == "exited":
            return self.start_container(name)
        if status == "running":
            return True
        return self.up(project_dir)

    def start_container(self, name):
        return self.run(["start", name]).return_code == 0

    def stop_container(self, name):
        return self.run(["stop", name]).return_code == 0

    def restart_container(self, name):
        return self.run(["restart", name]).return_code == 0

    # -- volumes -----------------------------------------------------------
    def volume_exists(self, name):
        return self.run(["volume", "inspect", name]).return_code == 0

    def create_volumes(self, project, volumes):
        created = []
        for spec in volumes:
            if spec.get("skip_volume") is True:
                continue
            name = volume_name(project, spec["name"])
            if self.volume_exists(name):
                continue
            res = self.run(["volume", "create", "--label", f"{TOOL_LABEL}=true",
                            "--label", f"{PROJECT_LABEL}={project}", name])
            if res.return_code == 0:
                created.append(name)
        return created

    # -- networks ----------------------------------------------------------
    def network_exists(self, name):
        return self.run(["network", "inspect", name]).return_code == 0

    def create_network(self, project, name=None):
        name = name or project_prefix(project)
        return self.run(["network", "create", "--label", f"{TOOL_LABEL}=true",
                         "--label", f"{PROJECT_LABEL}={project}", name]).return_code == 0

    def connect_network(self, network, container):
        if self.run(["network", "connect", network, container]).return_code != 0:
            raise ContainerError(f"There was some error connecting to {container}.")
        self.logger.success(f"Connected {container} to network {network}.")

    def disconnect_network(self, network, container):
        if self.run(["network", "disconnect", network, container]).return_code == 0:
            self.logger.log(f"Disconnected {container} from network {network}.")
            return True
        self.logger.warning(f"Error in disconnecting from Docker network of {container}")
        return False

    def remove_network(self, name):
        return self.run(["network", "rm", name]).return_code == 0


def project_prefix(project):
    """Deterministic, runtime-safe prefix for project-scoped resources."""
    clean = "".join(c for c in project.lower() if c.isalnum())
    if not clean:
        clean = hashlib.sha1(project.encode()).hexdigest()[:12]
    return clean


def volume_name(project, name):
    return f"{project_prefix(project)}_{name}"


def mount_entries(project, volumes, platform=None):
    """Return compose volume mount entries for the current platform."""
    platform = platform or sys.platform
    entries = []
    for spec in volumes:
        if platform == "darwin" and spec.get("skip_darwin"):
            continue
        if platform.startswith("linux") and spec.get("skip_linux"):
            continue
        target = spec.get("path_in_container") or spec.get("target")
        if platform == "darwin" and spec.get("host_path"):
            source = spec["host_path"]
        else:
            source = volume_name(project, spec["name"])
        entry = f"{source}:{target}"
        if spec.get("mode"):
            entry += f":{spec['mode']}"
        entries.append(entry)
    return entries
