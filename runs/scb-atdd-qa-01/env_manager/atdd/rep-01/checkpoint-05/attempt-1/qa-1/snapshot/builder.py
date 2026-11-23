"""Standalone installer package generation for `rig build`."""
import os
import shutil
import tarfile
from shlex import quote

INSTALLER_NAME = "install.sh"
DEFAULT_OUTPUT = "build"


# --------------------------------------------------------------------------
# Source path mapping
# --------------------------------------------------------------------------

def packaged_path(root_abs, module, source):
    """Return the package-relative path (posix) of a plan source file."""
    rel = os.path.relpath(source, root_abs)
    if rel == os.curdir or rel.startswith(os.pardir + os.sep) or rel == os.pardir:
        rel = os.path.join(module, "_external", os.path.basename(source))
    return rel.replace(os.sep, "/")


# --------------------------------------------------------------------------
# Command generation
# --------------------------------------------------------------------------

def _sh(cmd):
    """Run a free-form shell command string."""
    return "bash -c %s" % quote(cmd)


def _pkg_install(manager, name, cask=False):
    if manager == "brew":
        return "brew install %s%s" % ("--cask " if cask else "", quote(name))
    if manager == "apt":
        return "$SUDO apt-get install -y %s" % quote(name)
    if manager == "yum":
        return "$SUDO yum install -y %s" % quote(name)
    return "%s install %s" % (quote(str(manager)), quote(name))


def _runtime(manager, language, version):
    m, l, v = quote(manager), quote(language), quote(version)
    if manager in ("pyenv", "rbenv", "nodenv", "goenv", "tfenv"):
        return "%s install -s %s" % (m, v)
    if manager == "asdf":
        return "{ asdf plugin add %s >/dev/null 2>&1 || true; } && asdf install %s %s" % (l, l, v)
    if manager == "nvm":
        return "nvm install %s" % v
    if manager == "jenv":
        return ('if [ -x /usr/libexec/java_home ]; then '
                'jenv add "$(/usr/libexec/java_home -v %s)"; '
                'else jenv add %s; fi' % (v, v))
    if manager == "sdkman" or manager == "sdk":
        return "sdk install %s %s" % (l, v)
    return "%s install %s" % (m, v)


def _plugin(manager, plugin):
    m, p = quote(manager), quote(plugin)
    if manager == "pyenv":
        return ('_rig_plugdir="${PYENV_ROOT:-$HOME/.pyenv}/plugins/"%s; '
                'if [ ! -d "$_rig_plugdir" ]; then '
                'mkdir -p "$(dirname "$_rig_plugdir")" && '
                'git clone %s "$_rig_plugdir"; fi'
                % (p, quote("https://github.com/pyenv/%s.git" % plugin)))
    if manager == "asdf":
        return "{ asdf plugin add %s || true; }" % p
    return "%s plugin install %s" % (m, p)


def _safe(s):
    return all(c.isalnum() or c in "-_." for c in s)


def _venv(manager, plugin, language, version, name):
    v, n = quote(version), quote(name)
    if manager == "pyenv":
        return ('if [ ! -e "${PYENV_ROOT:-$HOME/.pyenv}/versions/"%s ]; then '
                "pyenv virtualenv %s %s; fi" % (n, v, n))
    if manager == "asdf":
        return "asdf %s create %s %s" % (quote(plugin.replace("asdf-", "")), v, n)
    return "%s %s %s %s" % (quote(manager), quote(plugin), v, n)


def _dock(items):
    lines = ["dockutil --remove all --no-restart"]
    for item in items:
        path = item if item.startswith("/") else "/Applications/%s.app" % item
        lines.append("dockutil --add %s --no-restart" % quote(path))
    lines.append("killall Dock || true")
    return "; ".join(lines)


def describe(action, src_rel):
    t = action["type"]
    if t == "install_package":
        return "install_package %s %s" % (action["manager"], action["package"])
    if t == "install_application":
        return "install_application %s %s" % (action["manager"], action["application"])
    if t in ("link", "copy"):
        return "%s %s %s" % (t, src_rel, action["destination"])
    if t == "run":
        return "run %s" % src_rel
    if t == "set_preference":
        return "set_preference %s" % action["name"]
    if t == "configure_dock":
        return "configure_dock %d items" % len(action["items"])
    if t == "install_runtime":
        return "install_runtime %s %s %s" % (action["manager"], action["language"],
                                             action["version"])
    if t == "install_plugin":
        return "install_plugin %s %s" % (action["manager"], action["plugin"])
    if t == "create_virtual_env":
        return "create_virtual_env %s %s %s" % (action["manager"], action["plugin"],
                                                action["name"])
    return t


def commands(action, src_rel):
    t = action["type"]
    if t == "install_package":
        return _pkg_install(action["manager"], action["package"])
    if t == "install_application":
        return _pkg_install(action["manager"], action["application"], cask=True)
    if t in ("link", "copy", "run"):
        sudo = "$SUDO " if action.get("elevated") else ""
        src = '"$SCRIPT_DIR"/%s' % quote(src_rel)
        if t == "run":
            return ('if [ -x %s ]; then %s%s; else %sbash %s; fi'
                    % (src, sudo, src, sudo, src))
        dest = quote(action["destination"])
        parent = quote(os.path.dirname(action["destination"]) or "/")
        if t == "link":
            return "%smkdir -p %s && %sln -sfn %s %s" % (sudo, parent, sudo, src, dest)
        return ("%smkdir -p %s && %srm -rf %s && %scp -R %s %s"
                % (sudo, parent, sudo, dest, sudo, src, dest))
    if t == "set_preference":
        apply = _sh(action["apply_command"])
        if "check_command" in action and "expected_state" in action:
            return ('if [ "$(%s 2>/dev/null)" != %s ]; then %s; fi'
                    % (_sh(action["check_command"]),
                       quote(str(action["expected_state"])), apply))
        return apply
    if t == "configure_dock":
        return _dock(action["items"])
    if t == "install_runtime":
        return _runtime(action["manager"], action["language"], action["version"])
    if t == "install_plugin":
        return _plugin(action["manager"], action["plugin"])
    if t == "create_virtual_env":
        return _venv(action["manager"], action["plugin"], action["language"],
                     action["version"], action["name"])
    return "true"


HEADER = """#!/usr/bin/env bash
# Generated by rig build -- profile: %(profile)s, os: %(os)s
set -eu

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help) echo "usage: $0 [--dry-run]"; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" = "0" ]; then SUDO=""; else SUDO="sudo"; fi

rig_step() {
  if [ "$DRY_RUN" = "1" ]; then
    printf '%%s\\n' "[rig] $1"
    return 0
  fi
  echo "[rig] $1" >&2
  eval "$2"
}

"""


def render_installer(profile, os_name, steps):
    out = [HEADER % {"profile": profile, "os": os_name}]
    for desc, cmd in steps:
        out.append("rig_step %s %s\n" % (quote(desc), quote(cmd)))
    out.append("\nexit 0\n")
    return "".join(out)


# --------------------------------------------------------------------------
# Package emission
# --------------------------------------------------------------------------

def package_plan(root_abs, plan):
    """Return (steps, files) for a plan: files maps package rel path -> source."""
    steps, files = [], {}
    for m in plan["modules"]:
        for act in m["actions"]:
            src_rel = None
            if act["type"] in ("link", "copy", "run"):
                src_rel = packaged_path(root_abs, m["name"], act["source"])
                files[src_rel] = act["source"]
            steps.append((describe(act, src_rel), commands(act, src_rel)))
    return steps, files


def _remove(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def emit_package(root, output, profile, os_name, plan, release):
    root_abs = os.path.abspath(root)
    out_dir = os.path.abspath(output if output is not None else DEFAULT_OUTPUT)
    name = "%s-%s" % (profile, os_name)
    pkg = os.path.join(out_dir, name)
    steps, files = package_plan(root_abs, plan)

    os.makedirs(out_dir, exist_ok=True)
    _remove(pkg)
    os.makedirs(pkg)
    for rel, src in sorted(files.items()):
        dest = os.path.join(pkg, *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.isdir(src):
            shutil.copytree(src, dest, symlinks=True)
        else:
            shutil.copy2(src, dest)
    inst = os.path.join(pkg, INSTALLER_NAME)
    with open(inst, "w", encoding="utf-8") as fh:
        fh.write(render_installer(profile, os_name, steps))
    os.chmod(inst, 0o755)

    entry = {"profile": profile, "os": os_name, "directory": pkg,
             "modules": [m["name"] for m in plan["modules"]]}
    if release:
        archive = pkg + ".tar.gz"
        _remove(archive)
        with tarfile.open(archive, "w:gz") as tf:
            # Package contents live at the archive root so extracting it
            # reproduces the package directory contents.
            for child in sorted(os.listdir(pkg)):
                tf.add(os.path.join(pkg, child), arcname=child)
        entry["archive"] = archive
    return entry
