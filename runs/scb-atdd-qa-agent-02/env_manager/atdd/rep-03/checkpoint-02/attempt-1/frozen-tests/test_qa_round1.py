"""Acceptance tests reproducing QA round 1 findings."""

from conftest import write


def _errors(rig, cfg, path="git/config.yaml"):
    r = rig("validate", cfg)
    assert r.code == 1, r.stdout
    out = r.out_json()
    assert out["valid"] is False
    entry = next(f for f in out["files"] if f["path"] == path)
    assert entry["valid"] is False
    assert entry["errors"]
    return entry["errors"]


def test_os_name_invalid_lists_allowed_values(rig, cfg):
    write(cfg, "git/config.yaml", 'version: "1"\nschema: module\nos:\n  name: windows\n')
    errs = _errors(rig, cfg)
    assert any("os.name" in e and "macos" in e and "linux" in e for e in errs), errs


def test_package_manager_invalid_lists_allowed_values(rig, cfg):
    write(cfg, "git/config.yaml",
          'version: "1"\nschema: module\nos:\n  name: linux\n  package_manager: pacman\n')
    errs = _errors(rig, cfg)
    assert any("os.package_manager" in e and "brew" in e and "apt" in e and "yum" in e
               for e in errs), errs


def test_action_source_empty_says_non_empty(rig, cfg):
    write(cfg, "git/config.yaml",
          'version: "1"\nschema: module\nactions:\n  - type: run\n    source: ""\n')
    errs = _errors(rig, cfg)
    assert any("actions[0].source" in e and "non-empty" in e for e in errs), errs


def test_plan_non_wildcard_trailing_slash_destination_normalised(rig, cfg, home):
    write(cfg, "shell/bashrc", "x")
    write(cfg, "shell/config.yaml",
          'version: "1"\nschema: module\nactions:\n'
          '  - type: copy\n    source: bashrc\n    destination: "~/cfg/"\n')
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "shell", "actions": [
        {"type": "copy", "source": str(cfg / "shell" / "bashrc"),
         "destination": str(home / "cfg"), "elevated": False},
    ]}]}
