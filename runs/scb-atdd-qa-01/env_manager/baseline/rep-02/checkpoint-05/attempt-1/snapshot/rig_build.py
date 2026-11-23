"""Standalone build package generation for rig."""
import os
import shlex
import shutil
import stat
import tarfile

INSTALLER_NAME = "install.sh"


class BuildError(Exception):
    def __init__(self, kind, details):
        Exception.__init__(self, kind)
        self.kind = kind
        self.details = details


def _q(value):
    return shlex.quote(str(value))


def leaf_profiles(manifest):
    profiles = manifest.get("profiles") or {}
    parents = set()
    for prof in profiles.values():
        ext = prof.get("extends") if isinstance(prof, dict) else None
        if isinstance(ext, str):
            parents.add(ext)
    return sorted(n for n in profiles if n not in parents)


def select_profiles(rig, root, profile):
    """Return list of profile names (None for default); raise on profile errors."""
    configs, payload = rig.run_validation(root)
    if not payload["valid"]:
        raise rig.PlanError("validation_failed", payload)
    manifest = rig._find_manifest(configs)
    if manifest is None:
        if profile is not None:
            raise rig.PlanError("no_manifest", "no manifest found but --profile was specified")
        return [None]
    profiles = manifest.get("profiles") or {}
    if profile is not None:
        if profile not in profiles:
            raise rig.PlanError("unknown_profile", "unknown profile '%s'" % profile)
        candidates = [profile]
    else:
        candidates = leaf_profiles(manifest)
    rig.resolve_profiles(manifest, rig.collect_modules(configs), candidates)
    return candidates


# ------------------------------------------------------------ script emission

def _dock_lines(items):
    lines = ['  defaults delete com.apple.dock persistent-apps >/dev/null 2>&1 || true']
    for item in items:
        path = item
        if not path.startswith("/") and not path.startswith("~"):
            if not path.endswith(".app"):
                path = path + ".app"
            path = "/Applications/" + path
        entry = ("<dict><key>tile-data</key><dict><key>file-data</key><dict>"
                 "<key>_CFURLString</key><string>%s</string>"
                 "<key>_CFURLStringType</key><integer>0</integer>"
                 "</dict></dict></dict>" % path)
        lines.append("  defaults write com.apple.dock persistent-apps -array-add %s" % _q(entry))
    lines.append("  killall Dock >/dev/null 2>&1 || true")
    return lines


def _pkg_cmd(manager, name, app, os_name):
    if manager == "brew":
        return "brew install %s%s" % ("--cask " if app else "", _q(name))
    if manager == "apt":
        return "$SUDO apt-get install -y %s" % _q(name)
    if manager == "yum":
        return "$SUDO yum install -y %s" % _q(name)
    return "%s install %s" % (_q(manager), _q(name))


def _runtime_cmd(manager, language, version):
    if manager == "pyenv":
        return "pyenv install -s %s" % _q(version)
    if manager == "rbenv":
        return "rbenv install -s %s" % _q(version)
    if manager == "nodenv":
        return "nodenv install -s %s" % _q(version)
    if manager == "asdf":
        return ("{ asdf plugin add %s >/dev/null 2>&1 || true; }; asdf install %s %s"
                % (_q(language), _q(language), _q(version)))
    if manager == "nvm":
        return "nvm install %s" % _q(version)
    if manager == "rustup":
        return "rustup toolchain install %s" % _q(version)
    return "%s install %s" % (_q(manager), _q(version))


def _plugin_cmd(manager, plugin):
    if manager == "pyenv":
        return ('_root="${PYENV_ROOT:-$(pyenv root 2>/dev/null || true)}"; _root="${_root:-$HOME/.pyenv}"; if [ ! -d "$_root/plugins/"%s ]; then '
                'mkdir -p "$_root/plugins" && git clone https://github.com/pyenv/%s.git '
                '"$_root/plugins/"%s; fi' % (_q(plugin), _q(plugin), _q(plugin)))
    if manager == "rbenv":
        return ('_root="${RBENV_ROOT:-$(rbenv root 2>/dev/null || true)}"; _root="${_root:-$HOME/.rbenv}"; if [ ! -d "$_root/plugins/"%s ]; then '
                'mkdir -p "$_root/plugins" && git clone https://github.com/rbenv/%s.git '
                '"$_root/plugins/"%s; fi' % (_q(plugin), _q(plugin), _q(plugin)))
    if manager == "asdf":
        return "asdf plugin add %s || true" % _q(plugin)
    return "%s plugin add %s" % (_q(manager), _q(plugin))


def _venv_cmd(manager, plugin, language, version, name):
    if manager == "pyenv":
        return ('if ! pyenv versions --bare 2>/dev/null | grep -qx %s; then '
                'pyenv virtualenv %s %s; fi' % (_q(name), _q(version), _q(name)))
    if manager == "asdf":
        return "asdf %s %s %s" % (_q(plugin.replace("asdf-", "", 1)), _q(version), _q(name))
    return "%s %s %s %s" % (_q(manager), _q(plugin), _q(version), _q(name))


def _action_script(act, rel_src, os_name):
    """Return (dry_line, [shell lines]) for one action."""
    t = act["type"]
    if t in ("install_package", "install_application"):
        key = "package" if t == "install_package" else "application"
        dry = "%s %s %s" % (t, act["manager"], act[key])
        return dry, ["  " + _pkg_cmd(act["manager"], act[key], t == "install_application",
                                     os_name)]
    if t in ("link", "copy"):
        dest = act["destination"]
        dry = "%s %s %s" % (t, rel_src, dest)
        sudo = "$SUDO " if act.get("elevated") else ""
        lines = ['  _src="$SCRIPT_DIR/"%s' % _q(rel_src),
                 '  _dst=%s' % _q(dest),
                 '  %smkdir -p "$(dirname "$_dst")"' % sudo]
        if t == "link":
            lines.append('  if [ -L "$_dst" ] || [ -f "$_dst" ]; then %srm -f "$_dst"; fi' % sudo)
            lines.append('  %sln -s "$_src" "$_dst"' % sudo)
        else:
            lines.append('  if [ -L "$_dst" ]; then %srm -f "$_dst"; fi' % sudo)
            lines.append('  if [ -d "$_src" ]; then %scp -R "$_src/." "$_dst"; '
                         'else %scp "$_src" "$_dst"; fi' % (sudo, sudo))
        return dry, lines
    if t == "run":
        dry = "run %s" % rel_src
        sudo = "$SUDO " if act.get("elevated") else ""
        return dry, ['  _src="$SCRIPT_DIR/"%s' % _q(rel_src),
                     '  if [ -x "$_src" ]; then %s"$_src"; else %sbash "$_src"; fi'
                     % (sudo, sudo)]
    if t == "set_preference":
        dry = "set_preference %s" % act["name"]
        apply_cmd = act["apply_command"]
        if "check_command" in act and "expected_state" in act:
            return dry, [
                '  _current="$(eval %s 2>/dev/null || true)"' % _q(act["check_command"]),
                '  if [ "$_current" != %s ]; then eval %s; fi'
                % (_q(act["expected_state"]), _q(apply_cmd))]
        return dry, ["  eval %s" % _q(apply_cmd)]
    if t == "configure_dock":
        return "configure_dock %d items" % len(act["items"]), _dock_lines(act["items"])
    if t == "install_runtime":
        dry = "install_runtime %s %s %s" % (act["manager"], act["language"], act["version"])
        return dry, ["  " + _runtime_cmd(act["manager"], act["language"], act["version"])]
    if t == "install_plugin":
        dry = "install_plugin %s %s" % (act["manager"], act["plugin"])
        return dry, ["  " + _plugin_cmd(act["manager"], act["plugin"])]
    if t == "create_virtual_env":
        dry = "create_virtual_env %s %s %s" % (act["manager"], act["plugin"], act["name"])
        return dry, ["  " + _venv_cmd(act["manager"], act["plugin"], act.get("language"),
                                      act["version"], act["name"])]
    return "%s" % t, ["  :"]


def render_installer(plan, rel_sources, os_name):
    out = [
        "#!/usr/bin/env bash",
        "# Generated by rig build. Standalone installer.",
        "_FAILED=0",
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"',
        'cd "$SCRIPT_DIR"',
        "DRY_RUN=0",
        'for _arg in "$@"; do',
        '  case "$_arg" in',
        '    --dry-run) DRY_RUN=1 ;;',
        '  esac',
        "done",
        'if [ "$(id -u)" -eq 0 ] || ! command -v sudo >/dev/null 2>&1; then SUDO=""; '
        'else SUDO="sudo"; fi',
        "",
    ]
    idx = 0
    for mod in plan["modules"]:
        for act in mod["actions"]:
            rel = rel_sources.get(id(act))
            dry, lines = _action_script(act, rel, os_name)
            idx += 1
            out.append("# module: %s" % mod["name"])
            out.append("if [ \"$DRY_RUN\" -eq 1 ]; then")
            out.append("  printf '%%s\\n' %s" % _q("[rig] " + dry))
            out.append("else")
            out.append("  (")
            out.append("  set -e")
            out.extend(lines)
            out.append("  ) || _FAILED=1")
            out.append("fi")
    out.append('exit "$_FAILED"')
    return "\n".join(out) + "\n"


# ------------------------------------------------------------ packaging

def _rel_source(src, root_abs):
    rel = os.path.relpath(src, root_abs).replace(os.sep, "/")
    if rel.startswith("../") or rel == "..":
        parts = [p for p in rel.split("/") if p not in ("..", ".")]
        rel = "_external/" + "/".join(parts)
    return rel


def _copy_source(src, dst):
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.isdir(src):
        if os.path.exists(dst):
            shutil.rmtree(dst)
        shutil.copytree(src, dst, symlinks=False)
    else:
        shutil.copy2(src, dst)


def _remove(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def write_package(plan, root_abs, pkg_dir, os_name):
    _remove(pkg_dir)
    os.makedirs(pkg_dir)
    rel_sources = {}
    copied = set()
    for mod in plan["modules"]:
        for act in mod["actions"]:
            if act["type"] not in ("link", "copy", "run"):
                continue
            rel = _rel_source(act["source"], root_abs)
            rel_sources[id(act)] = rel
            if rel in copied:
                continue
            copied.add(rel)
            _copy_source(act["source"], os.path.join(pkg_dir, *rel.split("/")))
    script = render_installer(plan, rel_sources, os_name)
    inst = os.path.join(pkg_dir, INSTALLER_NAME)
    with open(inst, "w") as fh:
        fh.write(script)
    mode = os.stat(inst).st_mode
    os.chmod(inst, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def write_archive(pkg_dir, archive_path):
    _remove(archive_path)
    with tarfile.open(archive_path, "w:gz") as tar:
        for name in sorted(os.listdir(pkg_dir)):
            tar.add(os.path.join(pkg_dir, name), arcname=name)


def run_build(rig, root, os_name, os_version, profile, output, release):
    if os_name is None:
        raise BuildError("missing_flag", "--os is required for build")
    if os_version is not None and os_version not in rig.OS_VERSIONS:
        raise rig.PlanError("unknown_os_version", "unknown version '%s'" % os_version)
    candidates = select_profiles(rig, root, profile)
    root_abs = os.path.abspath(root)

    plans = []
    for name in candidates:
        plan = rig.build_plan(root, os_name, None, os_version, name, check_all_profiles=False)
        plans.append((name or "default", plan))

    out_dir = output if output is not None else "rig-build"
    os.makedirs(out_dir, exist_ok=True)
    packages = []
    for name, plan in sorted(plans, key=lambda p: p[0]):
        base = "%s-%s-package" % (name, os_name)
        pkg_dir = os.path.join(out_dir, base)
        write_package(plan, root_abs, pkg_dir, os_name)
        entry = {"profile": name, "os": os_name, "directory": pkg_dir,
                 "modules": [m["name"] for m in plan["modules"]]}
        if release:
            archive = os.path.join(out_dir, base + ".tar.gz")
            write_archive(pkg_dir, archive)
            entry["archive"] = archive
        packages.append(entry)
    return {"packages": packages}
