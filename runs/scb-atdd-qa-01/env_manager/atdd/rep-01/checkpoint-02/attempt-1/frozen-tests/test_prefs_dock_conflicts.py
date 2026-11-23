"""Acceptance tests for the `preferences` and `dock` schemas, OS version
filtering, and destination conflict detection."""

import pytest

VERSIONS = ["yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
            "catalina", "big_sur", "monterey", "ventura", "sonoma"]


def mod(**extra):
    cfg = {"version": "1", "schema": "module"}
    cfg.update(extra)
    return cfg


def pref(name="P", **extra):
    p = {"name": name, "domain": "com.apple.dock", "key": "k-" + name,
         "value": False, "value_type": "bool",
         "apply_command": "defaults write com.apple.dock k-%s -bool false" % name}
    p.update(extra)
    return p


def prefs(*entries):
    return {"version": "1", "schema": "preferences", "preferences": list(entries)}


def dock(items=("Safari",), **extra):
    d = {"version": "1", "schema": "dock", "os": "macos", "items": list(items)}
    d.update(extra)
    return d


def file_errors(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    e = matches[0]
    assert e["valid"] is False, payload
    assert isinstance(e.get("errors"), list) and e["errors"], payload
    return e["errors"]


def all_errors(payload):
    return [m for f in payload["files"] for m in f.get("errors", [])]


def module(plan, name):
    ms = [m for m in plan["modules"] if m["name"] == name]
    assert len(ms) == 1, plan
    return ms[0]


# --------------------------------------------------------------------------
# Spec example
# --------------------------------------------------------------------------

SYSTEM_MODULE = """\
version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - dockutil
"""

SYSTEM_PREFS = """\
version: "1"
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


def test_spec_example(rig, tree):
    tree.write("system/module.yaml", SYSTEM_MODULE)
    tree.write("system/preferences.yaml", SYSTEM_PREFS)
    r = rig("plan", tree.path, "--os", "macos", "--os-version", "catalina")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "system", "actions": [
        {"type": "install_package", "manager": "brew", "package": "dockutil"},
        {"type": "set_preference", "name": "Disable auto-rearranging",
         "domain": "com.apple.dock", "key": "mru-spaces", "value": False,
         "value_type": "bool",
         "apply_command": "defaults write com.apple.dock mru-spaces -bool false"},
    ]}]}


def test_validate_accepts_preferences_and_dock(rig, tree):
    tree.write("system/module.yaml", SYSTEM_MODULE)
    tree.write("system/preferences.yaml", SYSTEM_PREFS)
    tree.write("dock/dock.yaml", 'version: "1"\nschema: "dock"\nos: macos\n'
               'items:\n  - Launchpad\n  - Safari\n')
    r = rig("validate", tree.path)
    assert r.code == 0, r.stdout
    assert r.out_json() == {"valid": True, "files": [
        {"path": "dock/dock.yaml", "valid": True},
        {"path": "system/module.yaml", "valid": True},
        {"path": "system/preferences.yaml", "valid": True},
    ]}


# --------------------------------------------------------------------------
# set_preference output
# --------------------------------------------------------------------------

def test_full_preference_action_with_check(rig, tree):
    tree.write("sys/preferences.yaml", """\
version: "1"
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
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "sys", "actions": [{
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


def test_check_command_without_expected_state(rig, tree):
    tree.write("sys/p.json", prefs(pref("A", check_command="defaults read x")))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    act = r.out_json()["modules"][0]["actions"][0]
    assert act["check_command"] == "defaults read x"
    assert "expected_state" not in act


def test_no_check_command_omits_both(rig, tree):
    tree.write("sys/p.json", prefs(pref("A")))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    act = r.out_json()["modules"][0]["actions"][0]
    assert "check_command" not in act
    assert "expected_state" not in act
    assert set(act) == {"type", "name", "domain", "key", "value", "value_type",
                        "apply_command"}


def test_values_preserved_as_written(rig, tree):
    tree.write("sys/p.json", prefs(
        pref("I", value=36, value_type="int"),
        pref("F", value=1.5, value_type="float"),
        pref("S", value="YES", value_type="string"),
        pref("B", value=True, value_type="bool"),
    ))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [(a["name"], a["value"], a["value_type"]) for a in acts] == [
        ("I", 36, "int"), ("F", 1.5, "float"), ("S", "YES", "string"),
        ("B", True, "bool")]
    assert isinstance(acts[0]["value"], int) and not isinstance(acts[0]["value"], bool)
    assert acts[3]["value"] is True


def test_enabled_false_omitted_and_default_true(rig, tree):
    tree.write("sys/p.json", prefs(pref("A"), pref("B", enabled=False),
                                   pref("C", enabled=True)))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert [a["name"] for a in r.out_json()["modules"][0]["actions"]] == ["A", "C"]


def test_preferences_only_dir_is_module(rig, tree):
    tree.write("apps/macos/p.json", prefs(pref("A")))
    tree.write("git/rig.json", mod())
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["apps/macos", "git"]


# --------------------------------------------------------------------------
# --os-version filtering
# --------------------------------------------------------------------------

@pytest.mark.parametrize("version,included", [
    ("sierra", False), ("high_sierra", False), ("mojave", True),
    ("catalina", True), ("ventura", True), ("sonoma", False)])
def test_version_range_inclusive(rig, tree, version, included):
    tree.write("sys/p.json", prefs(pref("R", min_version="mojave",
                                        max_version="ventura")))
    r = rig("plan", tree.path, "--os-version", version)
    assert r.code == 0, r.stderr
    names = [a["name"] for a in r.out_json()["modules"][0]["actions"]]
    assert names == (["R"] if included else [])


def test_open_ended_ranges(rig, tree):
    tree.write("sys/p.json", prefs(
        pref("min", min_version="big_sur"),
        pref("max", max_version="el_capitan"),
        pref("any"),
    ))
    expected = {
        "yosemite": ["max", "any"],
        "el_capitan": ["max", "any"],
        "sierra": ["any"],
        "big_sur": ["min", "any"],
        "sonoma": ["min", "any"],
    }
    for v, names in expected.items():
        r = rig("plan", tree.path, "--os-version", v)
        assert r.code == 0, r.stderr
        got = [a["name"] for a in r.out_json()["modules"][0]["actions"]]
        assert got == names, (v, got)


def test_no_os_version_includes_all_enabled(rig, tree):
    tree.write("sys/p.json", prefs(
        pref("a", min_version="sonoma"),
        pref("b", max_version="yosemite"),
        pref("c", min_version="sierra", max_version="sierra"),
        pref("d", enabled=False),
    ))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert [a["name"] for a in r.out_json()["modules"][0]["actions"]] == ["a", "b", "c"]


def test_all_prefs_filtered_module_still_present(rig, tree):
    tree.write("sys/p.json", prefs(pref("a", min_version="sonoma")))
    r = rig("plan", tree.path, "--os-version", "mojave")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "sys", "actions": []}]}


def test_os_version_does_not_affect_other_actions(rig, tree):
    tree.write("m/f", "x")
    tree.write("m/rig.json", mod(
        os={"name": "macos", "package_manager": "brew", "packages": ["git"]},
        actions=[{"type": "copy", "source": "f", "destination": "/opt/f"}]))
    tree.write("m/p.json", prefs(pref("a", max_version="yosemite")))
    r = rig("plan", tree.path, "--os-version", "sonoma")
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["install_package", "copy"]


def test_unknown_os_version(rig, tree):
    tree.write("sys/p.json", prefs(pref("a")))
    r = rig("plan", tree.path, "--os-version", "tiger")
    assert r.code == 1
    assert r.err_json() == {"error": "unknown_os_version",
                            "details": "unknown version 'tiger'"}
    assert r.stdout.strip() == ""


# --------------------------------------------------------------------------
# configure_dock
# --------------------------------------------------------------------------

DOCK_YAML = """\
version: "1"
schema: "dock"

os: macos

items:
  - Launchpad
  - Safari
  - Firefox
  - iTerm
  - System Preferences
"""


def test_dock_action(rig, tree):
    tree.write("desktop/dock.yaml", DOCK_YAML)
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "desktop", "actions": [{
        "type": "configure_dock",
        "items": ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"],
    }]}]}


def test_dock_item_order_preserved(rig, tree):
    tree.write("desktop/dock.json", dock(["Zed", "Alpha", "Mail", "Bear"]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json()["modules"][0]["actions"][0]["items"] == [
        "Zed", "Alpha", "Mail", "Bear"]


def test_dock_os_filter(rig, tree):
    tree.write("desktop/dock.yaml", DOCK_YAML)
    tree.write("git/rig.json", mod())
    r = rig("plan", tree.path, "--os", "macos")
    assert r.code == 0, r.stderr
    plan = r.out_json()
    assert [m["name"] for m in plan["modules"]] == ["desktop", "git"]
    assert module(plan, "desktop")["actions"][0]["type"] == "configure_dock"

    r = rig("plan", tree.path, "--os", "linux")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "git", "actions": []}]}


def test_module_action_ordering(rig, tree, home):
    tree.write("sys/zshrc", "x")
    tree.write("sys/rig.json", mod(
        os={"name": "macos", "package_manager": "brew",
            "packages": ["wget", "dockutil"], "applications": ["iterm2"]},
        actions=[{"type": "link", "source": "zshrc", "destination": "~/.zshrc"}]))
    tree.write("sys/prefs.json", prefs(pref("Second"), pref("First")))
    tree.write("sys/dock.json", dock(["Safari", "Mail"]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["type"] for a in acts] == [
        "install_package", "install_package", "install_application", "link",
        "set_preference", "set_preference", "configure_dock"]
    assert [acts[0]["package"], acts[1]["package"]] == ["dockutil", "wget"]
    assert [acts[4]["name"], acts[5]["name"]] == ["Second", "First"]
    assert acts[6] == {"type": "configure_dock", "items": ["Safari", "Mail"]}
    assert acts[3]["destination"] == str(home / ".zshrc")


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def test_unrecognized_schema_message(rig, tree):
    tree.write("a/rig.json", {"version": "1", "schema": "other"})
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = file_errors(r.out_json(), "a/rig.json")
    assert "schema: unrecognized schema 'other'" in errs, errs


def test_invalid_value_type(rig, tree):
    tree.write("a/p.json", prefs(pref("ok"), pref("bad", value_type="dict")))
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = file_errors(r.out_json(), "a/p.json")
    assert ("preferences[1].value_type: must be 'bool', 'int', 'string', or "
            "'float', got 'dict'") in errs, errs


def test_unknown_min_max_version(rig, tree):
    tree.write("a/p.json", prefs(pref("x", min_version="tiger"),
                                 pref("y", max_version="leopard")))
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = file_errors(r.out_json(), "a/p.json")
    assert "preferences[0].min_version: unknown version 'tiger'" in errs, errs
    assert "preferences[1].max_version: unknown version 'leopard'" in errs, errs


def test_min_later_than_max(rig, tree):
    tree.write("a/p.json", prefs(pref("x", min_version="sonoma",
                                      max_version="mojave")))
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = file_errors(r.out_json(), "a/p.json")
    assert ("preferences[0]: min_version 'sonoma' is later than max_version "
            "'mojave'") in errs, errs


def test_min_equal_max_valid(rig, tree):
    tree.write("a/p.json", prefs(pref("x", min_version="mojave",
                                      max_version="mojave")))
    r = rig("validate", tree.path)
    assert r.code == 0, r.stdout


@pytest.mark.parametrize("field", ["name", "domain", "key", "value",
                                   "value_type", "apply_command"])
def test_preference_required_fields(rig, tree, field):
    p = pref("x")
    del p[field]
    tree.write("a/p.json", prefs(p))
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = file_errors(r.out_json(), "a/p.json")
    assert any("preferences[0]" in e and field in e for e in errs), errs


@pytest.mark.parametrize("osval", [None, "linux"])
def test_dock_os_required_macos(rig, tree, osval):
    d = dock()
    if osval is None:
        del d["os"]
    else:
        d["os"] = osval
    tree.write("d/dock.json", d)
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = file_errors(r.out_json(), "d/dock.json")
    assert "dock: 'os' is required and must be 'macos'" in errs, errs


@pytest.mark.parametrize("items", ["missing", [], "Safari", ["Safari", 3]])
def test_dock_items_invalid(rig, tree, items):
    d = dock()
    if items == "missing":
        del d["items"]
    else:
        d["items"] = items
    tree.write("d/dock.json", d)
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = file_errors(r.out_json(), "d/dock.json")
    assert any("items" in e for e in errs), errs


def test_multiple_dock_configs(rig, tree):
    tree.write("a/dock.json", dock())
    tree.write("b/dock.json", dock())
    tree.write("c/rig.json", mod())
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    assert payload["valid"] is False
    msg = "multiple 'dock' schemas found — only one is allowed"
    assert msg in all_errors(payload), payload
    flagged = [f["path"] for f in payload["files"]
               if msg in f.get("errors", [])]
    assert flagged and set(flagged) <= {"a/dock.json", "b/dock.json"}
    c = [f for f in payload["files"] if f["path"] == "c/rig.json"][0]
    assert c == {"path": "c/rig.json", "valid": True}


def test_multiple_dock_fails_plan_even_when_filtered(rig, tree):
    tree.write("a/dock.json", dock())
    tree.write("b/dock.json", dock())
    tree.write("c/rig.json", mod(os={"name": "linux"}))
    v = rig("validate", tree.path)
    for args in (("--os", "linux"), ("--module", "c")):
        r = rig("plan", tree.path, *args)
        assert r.code == 1
        err = r.err_json()
        assert err["error"] == "validation_failed"
        assert err["details"] == v.out_json()
        assert r.stdout.strip() == ""


def test_invalid_preferences_fails_plan_even_when_filtered(rig, tree):
    tree.write("a/p.json", prefs(pref("x", value_type="list")))
    tree.write("c/rig.json", mod())
    r = rig("plan", tree.path, "--module", "c")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


# --------------------------------------------------------------------------
# Conflict detection
# --------------------------------------------------------------------------

def test_conflict_across_modules(rig, tree, home):
    tree.write("git/gitconfig", "x")
    tree.write("tools/gitconfig", "y")
    tree.write("git/rig.json", mod(actions=[
        {"type": "link", "source": "gitconfig", "destination": "~/.gitconfig"}]))
    tree.write("tools/rig.json", mod(actions=[
        {"type": "copy", "source": "gitconfig", "destination": "~/.gitconfig"}]))
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "conflict", "conflicts": [{
        "destination": str(home / ".gitconfig"),
        "sources": [
            {"module": "git", "type": "link",
             "source": str(tree.path / "git" / "gitconfig")},
            {"module": "tools", "type": "copy",
             "source": str(tree.path / "tools" / "gitconfig")},
        ]}]}


def test_conflict_same_module_and_sorting(rig, tree, home):
    for f in ("b", "a", "c"):
        tree.write(f"m/{f}", "x")
    tree.write("m/rig.json", mod(actions=[
        {"type": "copy", "source": "b", "destination": "/opt/z"},
        {"type": "link", "source": "c", "destination": "~/y"},
        {"type": "link", "source": "a", "destination": "/opt/z"},
        {"type": "copy", "source": "a", "destination": "~/y"},
    ]))
    r = rig("plan", tree.path)
    assert r.code == 1
    m = tree.path / "m"
    expected = sorted([
        {"destination": "/opt/z", "sources": [
            {"module": "m", "type": "link", "source": str(m / "a")},
            {"module": "m", "type": "copy", "source": str(m / "b")},
        ]},
        {"destination": str(home / "y"), "sources": [
            {"module": "m", "type": "copy", "source": str(m / "a")},
            {"module": "m", "type": "link", "source": str(m / "c")},
        ]},
    ], key=lambda c: c["destination"])
    assert r.err_json() == {"error": "conflict", "conflicts": expected}


def test_conflict_sources_sorted_by_module_source_type(rig, tree):
    tree.write("b/f", "x")
    tree.write("a/g", "x")
    tree.write("a/f", "x")
    tree.write("b/rig.json", mod(actions=[
        {"type": "copy", "source": "f", "destination": "/etc/t"}]))
    tree.write("a/rig.json", mod(actions=[
        {"type": "link", "source": "g", "destination": "/etc/t"},
        {"type": "link", "source": "f", "destination": "/etc/t"},
        {"type": "copy", "source": "f", "destination": "/etc/t"},
    ]))
    r = rig("plan", tree.path)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert err["conflicts"] == [{"destination": "/etc/t", "sources": [
        {"module": "a", "type": "copy", "source": str(tree.path / "a" / "f")},
        {"module": "a", "type": "link", "source": str(tree.path / "a" / "f")},
        {"module": "a", "type": "link", "source": str(tree.path / "a" / "g")},
        {"module": "b", "type": "copy", "source": str(tree.path / "b" / "f")},
    ]}]


def test_conflict_tilde_and_absolute_resolve_same(rig, tree, home):
    tree.write("a/f", "x")
    tree.write("b/f", "x")
    tree.write("a/rig.json", mod(actions=[
        {"type": "link", "source": "f", "destination": "~/.f"}]))
    tree.write("b/rig.json", mod(actions=[
        {"type": "link", "source": "f", "destination": str(home / ".f")}]))
    r = rig("plan", tree.path)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert [c["destination"] for c in err["conflicts"]] == [str(home / ".f")]


def test_run_actions_do_not_conflict(rig, tree):
    tree.write("a/s.sh", "x")
    tree.write("b/s.sh", "x")
    tree.write("a/rig.json", mod(actions=[
        {"type": "run", "source": "s.sh", "destination": "/opt/same"}]))
    tree.write("b/rig.json", mod(actions=[
        {"type": "run", "source": "s.sh", "destination": "/opt/same"},
        {"type": "copy", "source": "s.sh", "destination": "/opt/other"}]))
    tree.write("c/p.json", prefs(pref("x")))
    tree.write("d/p.json", prefs(pref("x")))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["a", "b", "c", "d"]


def test_conflict_checked_after_module_filter(rig, tree):
    tree.write("a/f", "x")
    tree.write("b/f", "x")
    tree.write("a/rig.json", mod(actions=[
        {"type": "link", "source": "f", "destination": "/etc/f"}]))
    tree.write("b/rig.json", mod(actions=[
        {"type": "copy", "source": "f", "destination": "/etc/f"}]))
    r = rig("plan", tree.path, "--module", "a")
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["a"]
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"


def test_conflict_checked_after_os_filter(rig, tree):
    tree.write("a/f", "x")
    tree.write("b/f", "x")
    tree.write("a/rig.json", mod(os={"name": "macos"}, actions=[
        {"type": "link", "source": "f", "destination": "/etc/f"}]))
    tree.write("b/rig.json", mod(os={"name": "linux"}, actions=[
        {"type": "copy", "source": "f", "destination": "/etc/f"}]))
    r = rig("plan", tree.path, "--os", "linux")
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["b"]
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"
