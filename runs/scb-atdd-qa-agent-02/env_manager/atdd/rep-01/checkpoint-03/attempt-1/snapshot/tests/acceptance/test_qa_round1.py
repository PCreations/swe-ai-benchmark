"""Acceptance tests reproducing QA round 1 findings."""
import pytest

from helpers import module, run, stderr_json, stdout_json, write


def file_entry(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    return matches[0]


def validate_errors(tmp_path, path):
    p = run("validate", tmp_path)
    assert p.returncode == 1, p.stdout + p.stderr
    payload = stdout_json(p)
    entry = file_entry(payload, path)
    assert entry["valid"] is False
    return payload, entry["errors"]


def plan_validation_failed(tmp_path):
    p = run("plan", tmp_path)
    assert p.returncode == 1, p.stdout + p.stderr
    assert p.stdout.strip() == ""
    err = stderr_json(p)
    assert err["error"] == "validation_failed"
    return err["details"]


def any_error(errors, *needles):
    return any(all(n in e for n in needles) for e in errors)


# 1. Bad os.name / os.package_manager values must list allowed values.

def test_os_name_invalid_lists_allowed_values(tmp_path):
    write(tmp_path, "git/config.json", module(os={"name": "windows"}))
    payload, errors = validate_errors(tmp_path, "git/config.json")
    assert any_error(errors, "os.name", "windows", "macos", "linux"), errors
    details = plan_validation_failed(tmp_path)
    assert details == payload


def test_package_manager_invalid_lists_allowed_values(tmp_path):
    write(tmp_path, "git/config.json",
          module(os={"name": "linux", "package_manager": "pacman"}))
    payload, errors = validate_errors(tmp_path, "git/config.json")
    assert any_error(errors, "os.package_manager", "pacman",
                     "brew", "apt", "yum"), errors
    details = plan_validation_failed(tmp_path)
    assert details == payload


# 2. Empty-string errors must say 'non-empty'.

@pytest.mark.parametrize("field", [
    "os.packages[0]",
    "os.applications[0]",
    "actions[0].source",
])
def test_empty_string_errors_say_non_empty(tmp_path, field):
    write(tmp_path, "git/config.json", module(
        os={"name": "linux", "package_manager": "apt",
            "packages": [""], "applications": [""]},
        actions=[{"type": "run", "source": ""}],
    ))
    payload, errors = validate_errors(tmp_path, "git/config.json")
    assert any_error(errors, field, "non-empty"), errors
    assert plan_validation_failed(tmp_path) == payload


# 3. Absolute action source error must say 'module-relative'.

def test_absolute_source_error_says_module_relative(tmp_path):
    write(tmp_path, "core/module.json", module(actions=[
        {"type": "copy", "source": "/etc/passwd", "destination": "/tmp/passwd"},
    ]))
    write(tmp_path, "core/etc/passwd", "x")
    payload, errors = validate_errors(tmp_path, "core/module.json")
    assert any_error(errors, "actions[0].source", "module-relative"), errors
    details = plan_validation_failed(tmp_path)
    assert details == payload
    entry = file_entry(details, "core/module.json")
    assert any_error(entry["errors"], "actions[0].source", "module-relative")


# 4. Non-wildcard destination with trailing slash is normalized, no filename.

def test_non_wildcard_trailing_slash_destination_normalized(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "cfg"
    write(root, "shell/bashrc", "x")
    write(root, "shell/config.json", module(actions=[
        {"type": "copy", "source": "bashrc", "destination": "~/cfg/"},
    ]))
    p = run("plan", root, home=str(home))
    assert p.returncode == 0, p.stdout + p.stderr
    out = stdout_json(p)
    assert out == {"modules": [{"name": "shell", "actions": [
        {"type": "copy", "source": str(root / "shell" / "bashrc"),
         "destination": f"{home}/cfg", "elevated": False},
    ]}]}


# 5. Flow-style YAML mappings must parse.

def test_flow_style_yaml_mapping_parses(tmp_path):
    write(tmp_path, "git/config.yaml",
          'version: "1"\n'
          "schema: module\n"
          "actions:\n"
          "  - {type: run, source: setup.sh}\n")
    write(tmp_path, "git/setup.sh", "echo hi")
    p = run("validate", tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert stdout_json(p) == {"valid": True, "files": [
        {"path": "git/config.yaml", "valid": True}]}
    p = run("plan", tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert stdout_json(p) == {"modules": [{"name": "git", "actions": [
        {"type": "run", "source": str(tmp_path / "git" / "setup.sh"),
         "elevated": False},
    ]}]}


def test_flow_style_yaml_mapping_parses_without_pyyaml(tmp_path):
    """Same scenario when PyYAML cannot be imported (built-in YAML parser)."""
    import os
    import subprocess
    import sys
    from helpers import RIG, ROOT

    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "yaml.py").write_text("raise ImportError('PyYAML disabled for test')\n")
    root = tmp_path / "cfg"
    write(root, "git/config.yaml",
          'version: "1"\n'
          "schema: module\n"
          "actions:\n"
          "  - {type: run, source: setup.sh}\n")
    write(root, "git/setup.sh", "echo hi")
    env = dict(os.environ)
    env["HOME"] = "/home/tester"
    env["PYTHONPATH"] = str(shim)
    for cmd in ("validate", "plan"):
        p = subprocess.run([sys.executable, str(RIG), cmd, str(root)],
                           capture_output=True, text=True, timeout=30,
                           cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL)
        assert p.returncode == 0, cmd + ": " + p.stdout + p.stderr
        out = stdout_json(p)
        if cmd == "validate":
            assert out == {"valid": True, "files": [
                {"path": "git/config.yaml", "valid": True}]}
        else:
            assert out == {"modules": [{"name": "git", "actions": [
                {"type": "run", "source": str(root / "git" / "setup.sh"),
                 "elevated": False}]}]}
