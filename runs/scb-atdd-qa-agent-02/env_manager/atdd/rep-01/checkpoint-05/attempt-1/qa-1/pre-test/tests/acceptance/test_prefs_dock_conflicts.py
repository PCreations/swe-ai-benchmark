"""Acceptance tests: preferences schema, dock schema, OS version filtering,
action ordering and destination conflict detection."""
import json

import pytest

from helpers import HOME, module, run, stderr_json, stdout_json, write


VERSIONS = ["yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
            "catalina", "big_sur", "monterey", "ventura", "sonoma"]


def plan_ok(*args):
    p = run("plan", *args)
    assert p.returncode == 0, p.stdout + p.stderr
    return stdout_json(p)


def names(plan):
    return [m["name"] for m in plan["modules"]]


def mod(plan, name):
    ms = [m for m in plan["modules"] if m["name"] == name]
    assert len(ms) == 1, plan
    return ms[0]


def prefs_cfg(*entries):
    return {"version": "1", "schema": "preferences", "preferences": list(entries)}


def pref(name, **kw):
    d = {
        "name": name,
        "domain": "com.example." + name,
        "key": name + "-key",
        "value": True,
        "value_type": "bool",
        "apply_command": "defaults write com.example.%s %s-key -bool true" % (name, name),
    }
    d.update(kw)
    return d


def pref_action(name, **kw):
    d = {
        "type": "set_preference",
        "name": name,
        "domain": "com.example." + name,
        "key": name + "-key",
        "value": True,
        "value_type": "bool",
        "apply_command": "defaults write com.example.%s %s-key -bool true" % (name, name),
    }
    d.update(kw)
    return d


def dock_cfg(items, os_name="macos"):
    d = {"version": "1", "schema": "dock", "items": items}
    if os_name is not None:
        d["os"] = os_name
    return d


def file_entry(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    return matches[0]


def validate_errors(tmp_path, path):
    p = run("validate", tmp_path)
    assert p.returncode == 1, p.stdout + p.stderr
    payload = stdout_json(p)
    entry = file_entry(payload, path)
    assert entry["valid"] is False, payload
    return entry["errors"]


def plan_validation_failed(tmp_path, *args):
    p = run("plan", tmp_path, *args)
    assert p.returncode == 1, p.stdout + p.stderr
    assert p.stdout.strip() == ""
    err = stderr_json(p)
    assert err["error"] == "validation_failed"
    return err["details"]


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------

SYSTEM_MODULE = """version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - dockutil
"""

SYSTEM_PREFS = """version: "1"
schema: "preferences"

preferences:
  - name: "Disable auto-rearranging"
    domain: com.apple.dock
    key: mru-spaces
    value: false
    value_type: bool
    apply_command: "defaults write com.apple.dock mru-spaces -bool false"
    min_version: mojave
  - name: "Show battery percentage"
    domain: com.apple.menuextra.battery
    key: ShowPercent
    value: "YES"
    value_type: string
    apply_command: "defaults write com.apple.menuextra.battery ShowPercent -string YES"
    enabled: false
"""


def test_spec_example(tmp_path):
    write(tmp_path, "system/module.yaml", SYSTEM_MODULE)
    write(tmp_path, "system/preferences.yaml", SYSTEM_PREFS)
    out = plan_ok(tmp_path, "--os", "macos", "--os-version", "catalina")
    assert out == {
        "modules": [
            {
                "name": "system",
                "actions": [
                    {"type": "install_package", "manager": "brew", "package": "dockutil"},
                    {
                        "type": "set_preference",
                        "name": "Disable auto-rearranging",
                        "domain": "com.apple.dock",
                        "key": "mru-spaces",
                        "value": False,
                        "value_type": "bool",
                        "apply_command": "defaults write com.apple.dock mru-spaces -bool false",
                    },
                ],
            }
        ]
    }


def test_spec_example_validates(tmp_path):
    write(tmp_path, "system/module.yaml", SYSTEM_MODULE)
    write(tmp_path, "system/preferences.yaml", SYSTEM_PREFS)
    p = run("validate", tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert stdout_json(p) == {
        "valid": True,
        "files": [
            {"path": "system/module.yaml", "valid": True},
            {"path": "system/preferences.yaml", "valid": True},
        ],
    }


def test_spec_example_os_version_sierra_drops_pref(tmp_path):
    write(tmp_path, "system/module.yaml", SYSTEM_MODULE)
    write(tmp_path, "system/preferences.yaml", SYSTEM_PREFS)
    out = plan_ok(tmp_path, "--os", "macos", "--os-version", "sierra")
    assert out == {"modules": [{"name": "system", "actions": [
        {"type": "install_package", "manager": "brew", "package": "dockutil"},
    ]}]}


# ---------------------------------------------------------------------------
# set_preference action shape
# ---------------------------------------------------------------------------

def test_full_preference_yaml_shape(tmp_path):
    write(tmp_path, "sys/preferences.yaml", """version: "1"
schema: "preferences"

preferences:
  - name: "Disable dock auto-rearranging"
    domain: com.apple.dock
    key: mru-spaces
    value: false
    value_type: bool
    check_command: "defaults read com.apple.dock mru-spaces"
    expected_state: "0"
    apply_command: "defaults write com.apple.dock mru-spaces -bool false"
    min_version: mojave
    max_version: ventura
    enabled: true
""")
    out = plan_ok(tmp_path)
    assert out == {"modules": [{"name": "sys", "actions": [{
        "type": "set_preference",
        "name": "Disable dock auto-rearranging",
        "domain": "com.apple.dock",
        "key": "mru-spaces",
        "value": False,
        "value_type": "bool",
        "apply_command": "defaults write com.apple.dock mru-spaces -bool false",
        "check_command": "defaults read com.apple.dock mru-spaces",
        "expected_state": "0",
    }]}]}


def test_preference_only_dir_is_module(tmp_path):
    write(tmp_path, "prefs/p.json", prefs_cfg(pref("a")))
    out = plan_ok(tmp_path)
    assert out == {"modules": [{"name": "prefs", "actions": [pref_action("a")]}]}


def test_check_command_without_expected_state(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(
        pref("a", check_command="defaults read x"),
        pref("b"),
        pref("c", check_command="defaults read c", expected_state="1"),
    ))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert acts == [
        pref_action("a", check_command="defaults read x"),
        pref_action("b"),
        pref_action("c", check_command="defaults read c", expected_state="1"),
    ]
    assert "expected_state" not in acts[0]
    assert "check_command" not in acts[1] and "expected_state" not in acts[1]


def test_values_preserved_exactly(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(
        pref("i", value=42, value_type="int"),
        pref("f", value=0.5, value_type="float"),
        pref("s", value="YES", value_type="string"),
        pref("b", value=False, value_type="bool"),
        pref("mismatch", value="1", value_type="int"),
    ))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    got = [(a["name"], a["value"], a["value_type"]) for a in acts]
    assert got == [
        ("i", 42, "int"),
        ("f", 0.5, "float"),
        ("s", "YES", "string"),
        ("b", False, "bool"),
        ("mismatch", "1", "int"),
    ]
    assert type(acts[0]["value"]) is int
    assert type(acts[3]["value"]) is bool


def test_disabled_preference_omitted(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(
        pref("a"), pref("b", enabled=False), pref("c", enabled=True),
    ))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["a", "c"]


def test_all_disabled_module_still_present(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("a", enabled=False)))
    assert plan_ok(tmp_path) == {"modules": [{"name": "p", "actions": []}]}


def test_preference_order_kept(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("zeta"), pref("alpha"), pref("mid")))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["zeta", "alpha", "mid"]


# ---------------------------------------------------------------------------
# configure_dock
# ---------------------------------------------------------------------------

DOCK_ITEMS = ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"]


def test_dock_yaml_example(tmp_path):
    write(tmp_path, "dock/dock.yaml", """version: "1"
schema: "dock"

os: macos

items:
  - Launchpad
  - Safari
  - Firefox
  - iTerm
  - System Preferences
""")
    out = plan_ok(tmp_path)
    assert out == {"modules": [{"name": "dock", "actions": [
        {"type": "configure_dock", "items": DOCK_ITEMS},
    ]}]}


def test_dock_item_order_preserved(tmp_path):
    items = ["Zed", "Alpha", "Mail", "Alpha2"]
    write(tmp_path, "d/dock.json", dock_cfg(items))
    acts = plan_ok(tmp_path, "--os", "macos")["modules"][0]["actions"]
    assert acts == [{"type": "configure_dock", "items": items}]


def test_dock_only_module_excluded_by_os_linux(tmp_path):
    write(tmp_path, "d/dock.json", dock_cfg(["Safari"]))
    write(tmp_path, "other/m.json", module())
    assert names(plan_ok(tmp_path, "--os", "linux")) == ["other"]
    assert names(plan_ok(tmp_path, "--os", "macos")) == ["d", "other"]
    assert names(plan_ok(tmp_path)) == ["d", "other"]


def test_dock_action_removed_by_os_linux_in_os_agnostic_module(tmp_path):
    write(tmp_path, "sys/m.json", module())
    write(tmp_path, "sys/dock.json", dock_cfg(["Safari"]))
    out = plan_ok(tmp_path, "--os", "linux")
    for m in out["modules"]:
        assert all(a["type"] != "configure_dock" for a in m["actions"]), out
    out = plan_ok(tmp_path, "--os", "macos")
    assert mod(out, "sys")["actions"] == [{"type": "configure_dock", "items": ["Safari"]}]


def test_dock_module_filter(tmp_path):
    write(tmp_path, "d/dock.json", dock_cfg(["Safari"]))
    write(tmp_path, "other/m.json", module())
    assert names(plan_ok(tmp_path, "--module", "other")) == ["other"]
    assert names(plan_ok(tmp_path, "--module", "d")) == ["d"]


# ---------------------------------------------------------------------------
# Action ordering
# ---------------------------------------------------------------------------

def test_full_action_ordering(tmp_path):
    d = tmp_path / "sys"
    write(d, "zshrc", "x")
    write(d, "setup.sh", "x")
    write(tmp_path, "sys/module.json", module(
        os={"name": "macos", "package_manager": "brew",
            "packages": ["wget", "dockutil"], "applications": ["iterm2"]},
        actions=[
            {"type": "run", "source": "setup.sh"},
            {"type": "link", "source": "zshrc", "destination": "~/.zshrc"},
        ],
    ))
    write(tmp_path, "sys/prefs.json", prefs_cfg(pref("second"), pref("first")))
    write(tmp_path, "sys/dock.json", dock_cfg(["Safari", "Mail"]))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert acts == [
        {"type": "install_package", "manager": "brew", "package": "dockutil"},
        {"type": "install_package", "manager": "brew", "package": "wget"},
        {"type": "install_application", "manager": "brew", "application": "iterm2"},
        {"type": "run", "source": str(d / "setup.sh"), "elevated": False},
        {"type": "link", "source": str(d / "zshrc"), "destination": HOME + "/.zshrc",
         "elevated": False},
        pref_action("second"),
        pref_action("first"),
        {"type": "configure_dock", "items": ["Safari", "Mail"]},
    ]


def test_ordering_independent_of_file_names(tmp_path):
    # Config file names sort dock < module < prefs; ordering must not follow them.
    write(tmp_path, "s/a_dock.json", dock_cfg(["Safari"]))
    write(tmp_path, "s/b_prefs.json", prefs_cfg(pref("p")))
    write(tmp_path, "s/c_module.json", module(os={
        "name": "macos", "package_manager": "brew", "packages": ["git"]}))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["install_package", "set_preference", "configure_dock"]


# ---------------------------------------------------------------------------
# OS version filtering
# ---------------------------------------------------------------------------

def _range_tree(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(
        pref("ranged", min_version="mojave", max_version="ventura"),
        pref("min_only", min_version="catalina"),
        pref("max_only", max_version="sierra"),
        pref("any"),
        pref("off", enabled=False),
    ))


@pytest.mark.parametrize("version,expected", [
    ("yosemite", ["max_only", "any"]),
    ("sierra", ["max_only", "any"]),
    ("high_sierra", ["any"]),
    ("mojave", ["ranged", "any"]),
    ("catalina", ["ranged", "min_only", "any"]),
    ("ventura", ["ranged", "min_only", "any"]),
    ("sonoma", ["min_only", "any"]),
])
def test_os_version_ranges_inclusive(tmp_path, version, expected):
    _range_tree(tmp_path)
    acts = plan_ok(tmp_path, "--os-version", version)["modules"][0]["actions"]
    assert [a["name"] for a in acts] == expected


def test_no_os_version_includes_all_enabled(tmp_path):
    _range_tree(tmp_path)
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["ranged", "min_only", "max_only", "any"]


def test_all_versions_accepted(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("any")))
    for v in VERSIONS:
        out = plan_ok(tmp_path, "--os-version", v)
        assert [a["name"] for a in out["modules"][0]["actions"]] == ["any"], v


def test_os_version_filtering_all_keeps_module(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("new", min_version="sonoma")))
    write(tmp_path, "q/m.json", module())
    out = plan_ok(tmp_path, "--os-version", "mojave")
    assert out == {"modules": [{"name": "p", "actions": []}, {"name": "q", "actions": []}]}


def test_os_version_does_not_affect_other_actions(tmp_path):
    write(tmp_path, "d/dock.json", dock_cfg(["Safari"]))
    write(tmp_path, "m/m.json", module(os={
        "name": "macos", "package_manager": "brew", "packages": ["git"]}))
    out = plan_ok(tmp_path, "--os-version", "yosemite")
    assert out == {"modules": [
        {"name": "d", "actions": [{"type": "configure_dock", "items": ["Safari"]}]},
        {"name": "m", "actions": [
            {"type": "install_package", "manager": "brew", "package": "git"}]},
    ]}


def test_os_version_with_module_filter(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("a", max_version="sierra"), pref("b")))
    write(tmp_path, "q/p.json", prefs_cfg(pref("c")))
    out = plan_ok(tmp_path, "--os-version", "sonoma", "--module", "p")
    assert out == {"modules": [{"name": "p", "actions": [pref_action("b")]}]}


def test_unknown_os_version(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("a")))
    p = run("plan", tmp_path, "--os-version", "tahoe")
    assert p.returncode == 1
    assert p.stdout.strip() == ""
    assert stderr_json(p) == {"error": "unknown_os_version",
                              "details": "unknown version 'tahoe'"}


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def test_valid_preferences_and_dock_validate(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("a", min_version="sierra", max_version="sierra")))
    write(tmp_path, "d/dock.json", dock_cfg(["Safari"]))
    p = run("validate", tmp_path)
    assert p.returncode == 0, p.stdout
    assert stdout_json(p) == {"valid": True, "files": [
        {"path": "d/dock.json", "valid": True},
        {"path": "p/p.json", "valid": True},
    ]}


def test_unrecognized_schema_message(tmp_path):
    write(tmp_path, "m/x.json", {"version": "1", "schema": "bogus"})
    errs = validate_errors(tmp_path, "m/x.json")
    assert "schema: unrecognized schema 'bogus'" in errs


@pytest.mark.parametrize("bad", ["boolean", "integer", "str", "double", "BOOL"])
def test_bad_value_type(tmp_path, bad):
    write(tmp_path, "p/p.json", prefs_cfg(pref("a"), pref("b", value_type=bad)))
    errs = validate_errors(tmp_path, "p/p.json")
    assert ("preferences[1].value_type: must be 'bool', 'int', 'string', or 'float', got '%s'"
            % bad) in errs


def test_unknown_min_version(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("a", min_version="leopard")))
    errs = validate_errors(tmp_path, "p/p.json")
    assert "preferences[0].min_version: unknown version 'leopard'" in errs


def test_unknown_max_version(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("a"), pref("b"), pref("c", max_version="tahoe")))
    errs = validate_errors(tmp_path, "p/p.json")
    assert "preferences[2].max_version: unknown version 'tahoe'" in errs


def test_min_later_than_max(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("a", min_version="ventura", max_version="mojave")))
    errs = validate_errors(tmp_path, "p/p.json")
    assert "preferences[0]: min_version 'ventura' is later than max_version 'mojave'" in errs


@pytest.mark.parametrize("field", ["name", "domain", "key", "value", "value_type",
                                   "apply_command"])
def test_missing_required_pref_field(tmp_path, field):
    entry = pref("a")
    del entry[field]
    write(tmp_path, "p/p.json", prefs_cfg(entry))
    errs = validate_errors(tmp_path, "p/p.json")
    assert any(field in e for e in errs), errs


def test_disabled_preference_still_validated(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("a", enabled=False, value_type="nope")))
    errs = validate_errors(tmp_path, "p/p.json")
    assert ("preferences[0].value_type: must be 'bool', 'int', 'string', or 'float', got 'nope'"
            in errs)


@pytest.mark.parametrize("os_val", [None, "linux", "macOS"])
def test_dock_os_required_macos(tmp_path, os_val):
    write(tmp_path, "d/dock.json", dock_cfg(["Safari"], os_name=os_val))
    errs = validate_errors(tmp_path, "d/dock.json")
    assert "dock: 'os' is required and must be 'macos'" in errs


@pytest.mark.parametrize("items", [[], "Safari", ["Safari", 3], None])
def test_dock_items_invalid(tmp_path, items):
    cfg = dock_cfg(["x"])
    cfg["items"] = items
    write(tmp_path, "d/dock.json", cfg)
    errs = validate_errors(tmp_path, "d/dock.json")
    assert any("items" in e for e in errs), errs


def test_dock_items_missing(tmp_path):
    cfg = dock_cfg(["x"])
    del cfg["items"]
    write(tmp_path, "d/dock.json", cfg)
    errs = validate_errors(tmp_path, "d/dock.json")
    assert any("items" in e for e in errs), errs


MULTI_DOCK = "multiple 'dock' schemas found — only one is allowed"


def test_multiple_docks_validation(tmp_path):
    write(tmp_path, "a/dock.json", dock_cfg(["Safari"]))
    write(tmp_path, "b/c/dock.json", dock_cfg(["Mail"]))
    write(tmp_path, "m/m.json", module())
    p = run("validate", tmp_path)
    assert p.returncode == 1
    out = stdout_json(p)
    assert out["valid"] is False
    flagged = [f["path"] for f in out["files"] if MULTI_DOCK in f.get("errors", [])]
    assert flagged, out
    assert set(flagged) <= {"a/dock.json", "b/c/dock.json"}
    assert file_entry(out, "m/m.json")["valid"] is True


@pytest.mark.parametrize("args", [(), ("--os", "linux"), ("--module", "m"),
                                  ("--os", "linux", "--module", "m")])
def test_multiple_docks_fail_plan_despite_filters(tmp_path, args):
    write(tmp_path, "a/dock.json", dock_cfg(["Safari"]))
    write(tmp_path, "b/dock.json", dock_cfg(["Mail"]))
    write(tmp_path, "m/m.json", module())
    details = plan_validation_failed(tmp_path, *args)
    assert details == stdout_json(run("validate", tmp_path))
    all_errors = [e for f in details["files"] for e in f.get("errors", [])]
    assert MULTI_DOCK in all_errors


def test_invalid_prefs_fail_plan_despite_filters(tmp_path):
    write(tmp_path, "p/p.json", prefs_cfg(pref("a", min_version="leopard")))
    write(tmp_path, "m/m.json", module())
    details = plan_validation_failed(tmp_path, "--module", "m", "--os-version", "sonoma")
    assert "preferences[0].min_version: unknown version 'leopard'" in json.dumps(details)


# ---------------------------------------------------------------------------
# Conflict detection
# ---------------------------------------------------------------------------

def test_conflict_across_modules(tmp_path):
    write(tmp_path, "git/gitconfig", "x")
    write(tmp_path, "tools/gitconfig", "x")
    write(tmp_path, "git/m.json", module(actions=[
        {"type": "link", "source": "gitconfig", "destination": "~/.gitconfig"}]))
    write(tmp_path, "tools/m.json", module(actions=[
        {"type": "copy", "source": "gitconfig", "destination": HOME + "/.gitconfig"}]))
    p = run("plan", tmp_path)
    assert p.returncode == 1
    assert p.stdout.strip() == ""
    assert stderr_json(p) == {
        "error": "conflict",
        "conflicts": [{
            "destination": HOME + "/.gitconfig",
            "sources": [
                {"module": "git", "type": "link", "source": str(tmp_path / "git/gitconfig")},
                {"module": "tools", "type": "copy", "source": str(tmp_path / "tools/gitconfig")},
            ],
        }],
    }


def test_conflict_within_module_and_sorting(tmp_path):
    for f in ("b", "a", "c"):
        write(tmp_path, "z/" + f, "x")
    write(tmp_path, "y/a", "x")
    write(tmp_path, "z/m.json", module(actions=[
        {"type": "link", "source": "b", "destination": "/etc/zz"},
        {"type": "copy", "source": "a", "destination": "/etc/zz"},
        {"type": "link", "source": "a", "destination": "/etc/zz"},
        {"type": "link", "source": "c", "destination": "/etc/aa"},
        {"type": "copy", "source": "b", "destination": "/etc/aa"},
        {"type": "link", "source": "c", "destination": "/etc/unique"},
    ]))
    write(tmp_path, "y/m.json", module(actions=[
        {"type": "copy", "source": "a", "destination": "/etc/zz"}]))
    p = run("plan", tmp_path)
    assert p.returncode == 1
    assert p.stdout.strip() == ""
    z = tmp_path / "z"
    assert stderr_json(p) == {
        "error": "conflict",
        "conflicts": [
            {"destination": "/etc/aa", "sources": [
                {"module": "z", "type": "copy", "source": str(z / "b")},
                {"module": "z", "type": "link", "source": str(z / "c")},
            ]},
            {"destination": "/etc/zz", "sources": [
                {"module": "y", "type": "copy", "source": str(tmp_path / "y/a")},
                {"module": "z", "type": "copy", "source": str(z / "a")},
                {"module": "z", "type": "link", "source": str(z / "a")},
                {"module": "z", "type": "link", "source": str(z / "b")},
            ]},
        ],
    }


def test_conflict_after_hidden_and_tilde_resolution(tmp_path):
    write(tmp_path, "a/vimrc", "x")
    write(tmp_path, "b/vimrc", "x")
    write(tmp_path, "a/m.json", module(actions=[
        {"type": "link", "source": "vimrc", "destination": "~/vimrc", "hidden": True}]))
    write(tmp_path, "b/m.json", module(actions=[
        {"type": "copy", "source": "vimrc", "destination": "/home/tester/./.vimrc"}]))
    p = run("plan", tmp_path)
    assert p.returncode == 1
    err = stderr_json(p)
    assert err["error"] == "conflict"
    assert [c["destination"] for c in err["conflicts"]] == [HOME + "/.vimrc"]


def test_conflict_from_wildcard(tmp_path):
    write(tmp_path, "a/zshrc", "x")
    write(tmp_path, "a/other", "x")
    write(tmp_path, "b/zshrc", "x")
    write(tmp_path, "a/m.json", module(actions=[
        {"type": "link", "source": "*", "destination": "~/"}]))
    write(tmp_path, "b/m.json", module(actions=[
        {"type": "link", "source": "zshrc", "destination": "~/zshrc"}]))
    p = run("plan", tmp_path)
    assert p.returncode == 1
    err = stderr_json(p)
    assert err == {"error": "conflict", "conflicts": [{
        "destination": HOME + "/zshrc",
        "sources": [
            {"module": "a", "type": "link", "source": str(tmp_path / "a/zshrc")},
            {"module": "b", "type": "link", "source": str(tmp_path / "b/zshrc")},
        ]}]}


def test_run_actions_do_not_conflict(tmp_path):
    write(tmp_path, "a/s.sh", "x")
    write(tmp_path, "a/f", "x")
    write(tmp_path, "a/m.json", module(actions=[
        {"type": "run", "source": "s.sh", "destination": "/etc/x"},
        {"type": "run", "source": "s.sh", "destination": "/etc/x"},
        {"type": "copy", "source": "f", "destination": "/etc/x"},
    ]))
    out = plan_ok(tmp_path)
    assert len(out["modules"][0]["actions"]) == 3


def test_non_file_actions_do_not_conflict(tmp_path):
    write(tmp_path, "a/m.json", module(os={
        "name": "macos", "package_manager": "brew", "packages": ["git"]}))
    write(tmp_path, "b/m.json", module(os={
        "name": "macos", "package_manager": "brew", "packages": ["git"]}))
    write(tmp_path, "a/p.json", prefs_cfg(pref("same")))
    write(tmp_path, "b/p.json", prefs_cfg(pref("same")))
    out = plan_ok(tmp_path)
    assert names(out) == ["a", "b"]


def test_conflict_respects_module_filter(tmp_path):
    write(tmp_path, "a/f", "x")
    write(tmp_path, "b/f", "x")
    write(tmp_path, "a/m.json", module(actions=[
        {"type": "link", "source": "f", "destination": "~/f"}]))
    write(tmp_path, "b/m.json", module(actions=[
        {"type": "link", "source": "f", "destination": "~/f"}]))
    out = plan_ok(tmp_path, "--module", "a")
    assert names(out) == ["a"]
    p = run("plan", tmp_path, "--module", "a", "b")
    assert p.returncode == 1
    assert stderr_json(p)["error"] == "conflict"


def test_conflict_respects_os_filter(tmp_path):
    write(tmp_path, "mac/f", "x")
    write(tmp_path, "lin/f", "x")
    write(tmp_path, "mac/m.json", module(os={"name": "macos"}, actions=[
        {"type": "copy", "source": "f", "destination": "/etc/f"}]))
    write(tmp_path, "lin/m.json", module(os={"name": "linux"}, actions=[
        {"type": "copy", "source": "f", "destination": "/etc/f"}]))
    assert names(plan_ok(tmp_path, "--os", "macos")) == ["mac"]
    assert names(plan_ok(tmp_path, "--os", "linux")) == ["lin"]
    p = run("plan", tmp_path)
    assert p.returncode == 1
    assert stderr_json(p)["error"] == "conflict"


def test_validation_precedes_conflict(tmp_path):
    write(tmp_path, "a/f", "x")
    write(tmp_path, "b/f", "x")
    write(tmp_path, "a/m.json", module(actions=[
        {"type": "link", "source": "f", "destination": "/etc/f"}]))
    write(tmp_path, "b/m.json", module(actions=[
        {"type": "link", "source": "f", "destination": "/etc/f"}]))
    write(tmp_path, "c/p.json", prefs_cfg(pref("x", value_type="nope")))
    details = plan_validation_failed(tmp_path)
    assert details["valid"] is False
