import json

import pytest

from conftest import write

VERSIONS = ["yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
            "catalina", "big_sur", "monterey", "ventura", "sonoma"]


def pref_yaml(entries):
    """entries: list of dicts -> preferences YAML (serialized via JSON-in-YAML)."""
    doc = {"version": "1", "schema": "preferences", "preferences": entries}
    return json.dumps(doc)


def pref(name="P", /, **kw):
    e = {
        "name": name,
        "domain": "com.example",
        "key": "k_" + name,
        "value": True,
        "value_type": "bool",
        "apply_command": f"defaults write com.example k_{name} -bool true",
    }
    e.update(kw)
    return {k: v for k, v in e.items() if v is not MISSING}


MISSING = object()


def write_prefs(cfg, rel, entries):
    write(cfg, rel, pref_yaml(entries))


def dock_yaml(items=("Safari", "Firefox"), os_name="macos"):
    lines = ['version: "1"', 'schema: "dock"']
    if os_name is not None:
        lines.append(f"os: {os_name}")
    lines.append("items:")
    for it in items:
        lines.append(f"  - {it}")
    return "\n".join(lines) + "\n"


def module_yaml(os_name=None, pm=None, packages=None, actions=""):
    lines = ['version: "1"', 'schema: "module"']
    if os_name:
        lines.append("os:")
        lines.append(f"  name: {os_name}")
        if pm:
            lines.append(f"  package_manager: {pm}")
        if packages is not None:
            lines.append("  packages: [" + ", ".join(packages) + "]")
    text = "\n".join(lines) + "\n"
    if actions:
        text += "actions:\n" + actions
    return text


def names(plan):
    return [m["name"] for m in plan["modules"]]


def mod_actions(plan, name):
    for m in plan["modules"]:
        if m["name"] == name:
            return m["actions"]
    raise AssertionError(f"module {name} not in {plan}")


def file_errors(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            assert f["valid"] is False, f
            return f["errors"]
    raise AssertionError(f"{path} not in {payload}")


def file_valid(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f["valid"]
    raise AssertionError(f"{path} not in {payload}")


# --------------------------------------------------------------------------
# Spec example
# --------------------------------------------------------------------------

SPEC_MODULE = """\
version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - dockutil
"""

SPEC_PREFS = """\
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


def test_spec_example(rig, cfg):
    write(cfg, "system/module.yaml", SPEC_MODULE)
    write(cfg, "system/preferences.yaml", SPEC_PREFS)
    r = rig("plan", cfg, "--os", "macos", "--os-version", "catalina")
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "modules": [{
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
        }]
    }


def test_spec_example_validates(rig, cfg):
    write(cfg, "system/module.yaml", SPEC_MODULE)
    write(cfg, "system/preferences.yaml", SPEC_PREFS)
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    p = r.out_json()
    assert p["valid"] is True
    assert sorted(f["path"] for f in p["files"]) == [
        "system/module.yaml", "system/preferences.yaml"]


# --------------------------------------------------------------------------
# set_preference action
# --------------------------------------------------------------------------

FULL_PREF = """\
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
"""


def test_full_preference_action(rig, cfg):
    write(cfg, "sys/preferences.yaml", FULL_PREF)
    r = rig("plan", cfg)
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


def test_check_command_without_expected_state(rig, cfg):
    write_prefs(cfg, "sys/prefs.yaml", [pref("a", check_command="defaults read x")])
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    (a,) = mod_actions(r.out_json(), "sys")
    assert a["check_command"] == "defaults read x"
    assert "expected_state" not in a


def test_no_check_command_omits_both(rig, cfg):
    write_prefs(cfg, "sys/prefs.yaml", [pref("a")])
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    (a,) = mod_actions(r.out_json(), "sys")
    assert "check_command" not in a
    assert "expected_state" not in a
    assert set(a) == {"type", "name", "domain", "key", "value", "value_type",
                      "apply_command"}


def test_values_preserved_exactly(rig, cfg):
    write_prefs(cfg, "sys/prefs.yaml", [
        pref("b", value=False, value_type="bool"),
        pref("i", value=36, value_type="int"),
        pref("s", value="YES", value_type="string"),
        pref("f", value=1.5, value_type="float"),
    ])
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    acts = mod_actions(r.out_json(), "sys")
    got = [(a["name"], a["value"], a["value_type"]) for a in acts]
    assert got == [("b", False, "bool"), ("i", 36, "int"),
                   ("s", "YES", "string"), ("f", 1.5, "float")]
    assert acts[0]["value"] is False
    assert isinstance(acts[1]["value"], int) and not isinstance(acts[1]["value"], bool)
    assert isinstance(acts[3]["value"], float)


def test_preferences_keep_list_order(rig, cfg):
    write_prefs(cfg, "sys/prefs.yaml", [pref("zeta"), pref("alpha"), pref("mid")])
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    assert [a["name"] for a in mod_actions(r.out_json(), "sys")] == [
        "zeta", "alpha", "mid"]


def test_enabled_false_omitted_and_enabled_true_kept(rig, cfg):
    write_prefs(cfg, "sys/prefs.yaml", [
        pref("on", enabled=True), pref("off", enabled=False), pref("default")])
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    acts = mod_actions(r.out_json(), "sys")
    assert [a["name"] for a in acts] == ["on", "default"]
    assert all("enabled" not in a for a in acts)
    assert all("min_version" not in a and "max_version" not in a for a in acts)


def test_preferences_only_dir_is_module(rig, cfg):
    write_prefs(cfg, "tools/mac/prefs.yaml", [pref("a")])
    write(cfg, "other/config.yaml", module_yaml())
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["other", "tools/mac"]


def test_preferences_json_config(rig, cfg):
    write(cfg, "sys/prefs.json", pref_yaml([pref("a", value=3, value_type="int")]))
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    (a,) = mod_actions(r.out_json(), "sys")
    assert a["value"] == 3 and a["type"] == "set_preference"


# --------------------------------------------------------------------------
# --os-version filtering
# --------------------------------------------------------------------------

@pytest.mark.parametrize("ver,included", [
    ("sierra", False), ("high_sierra", False), ("mojave", True),
    ("catalina", True), ("ventura", True), ("sonoma", False),
])
def test_version_range_inclusive(rig, cfg, ver, included):
    write_prefs(cfg, "sys/prefs.yaml",
                [pref("r", min_version="mojave", max_version="ventura")])
    r = rig("plan", cfg, "--os-version", ver)
    assert r.code == 0, r.stderr
    acts = mod_actions(r.out_json(), "sys")
    assert [a["name"] for a in acts] == (["r"] if included else [])


def test_open_ended_ranges(rig, cfg):
    write_prefs(cfg, "sys/prefs.yaml", [
        pref("min_only", min_version="catalina"),
        pref("max_only", max_version="sierra"),
        pref("none"),
    ])
    expected = {
        "yosemite": ["max_only", "none"],
        "sierra": ["max_only", "none"],
        "high_sierra": ["none"],
        "catalina": ["min_only", "none"],
        "sonoma": ["min_only", "none"],
    }
    for ver, exp in expected.items():
        r = rig("plan", cfg, "--os-version", ver)
        assert r.code == 0, r.stderr
        assert [a["name"] for a in mod_actions(r.out_json(), "sys")] == exp, ver


def test_all_versions_accepted(rig, cfg):
    write_prefs(cfg, "sys/prefs.yaml", [pref("a")])
    for ver in VERSIONS:
        r = rig("plan", cfg, "--os-version", ver)
        assert r.code == 0, (ver, r.stderr)
        assert len(mod_actions(r.out_json(), "sys")) == 1


def test_no_os_version_includes_all_enabled(rig, cfg):
    write_prefs(cfg, "sys/prefs.yaml", [
        pref("old", max_version="yosemite"),
        pref("new", min_version="sonoma"),
        pref("off", enabled=False, min_version="sierra"),
    ])
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    assert [a["name"] for a in mod_actions(r.out_json(), "sys")] == ["old", "new"]


def test_all_filtered_still_module_with_empty_actions(rig, cfg):
    write_prefs(cfg, "sys/prefs.yaml", [pref("new", min_version="sonoma")])
    r = rig("plan", cfg, "--os-version", "mojave")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "sys", "actions": []}]}


def test_os_version_does_not_affect_other_actions(rig, cfg, home):
    write(cfg, "m/config.yaml", module_yaml(
        "macos", "brew", ["wget"],
        actions="  - type: link\n    source: rc\n    destination: ~/.rc\n"))
    write(cfg, "m/rc", "")
    write_prefs(cfg, "m/prefs.yaml", [pref("new", min_version="sonoma")])
    write(cfg, "d/dock.yaml", dock_yaml())
    r = rig("plan", cfg, "--os-version", "yosemite")
    assert r.code == 0, r.stderr
    p = r.out_json()
    assert [a["type"] for a in mod_actions(p, "m")] == ["install_package", "link"]
    assert [a["type"] for a in mod_actions(p, "d")] == ["configure_dock"]


def test_unknown_os_version(rig, cfg):
    write_prefs(cfg, "sys/prefs.yaml", [pref("a")])
    r = rig("plan", cfg, "--os-version", "tiger")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "unknown_os_version",
                            "details": "unknown version 'tiger'"}


# --------------------------------------------------------------------------
# configure_dock
# --------------------------------------------------------------------------

def test_dock_action(rig, cfg):
    write(cfg, "dock/dock.yaml", dock_yaml(
        ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"]))
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "dock", "actions": [{
        "type": "configure_dock",
        "items": ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"],
    }]}]}


def test_dock_preserves_item_order(rig, cfg):
    write(cfg, "d/dock.yaml", dock_yaml(["Zed", "Alpha", "Mail", "Bear"]))
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    (a,) = mod_actions(r.out_json(), "d")
    assert a["items"] == ["Zed", "Alpha", "Mail", "Bear"]


def test_dock_os_filter(rig, cfg):
    write(cfg, "d/dock.yaml", dock_yaml())
    write(cfg, "lin/config.yaml", module_yaml("linux"))
    r = rig("plan", cfg, "--os", "macos")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["d"]
    assert mod_actions(r.out_json(), "d")[0]["type"] == "configure_dock"
    r = rig("plan", cfg, "--os", "linux")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["lin"]


def test_module_filter_with_prefs_and_dock(rig, cfg):
    write(cfg, "d/dock.yaml", dock_yaml())
    write_prefs(cfg, "p/prefs.yaml", [pref("a")])
    write(cfg, "m/config.yaml", module_yaml())
    r = rig("plan", cfg, "--module", "p", "d")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["d", "p"]


def test_full_action_ordering(rig, cfg, home):
    write(cfg, "system/module.yaml", module_yaml(
        "macos", "brew", ["dockutil", "coreutils"],
        actions=(
            "  - type: run\n    source: setup.sh\n"
            "  - type: link\n    source: rc\n    destination: ~/.rc\n"
        )))
    write(cfg, "system/setup.sh", "")
    write(cfg, "system/rc", "")
    write_prefs(cfg, "system/prefs.yaml", [pref("second"), pref("first")])
    write(cfg, "system/dock.yaml", dock_yaml(["Safari"]))
    r = rig("plan", cfg, "--os", "macos")
    assert r.code == 0, r.stderr
    acts = mod_actions(r.out_json(), "system")
    assert [a["type"] for a in acts] == [
        "install_package", "install_package", "run", "link",
        "set_preference", "set_preference", "configure_dock"]
    assert [a["package"] for a in acts[:2]] == ["coreutils", "dockutil"]
    assert [a["name"] for a in acts[4:6]] == ["second", "first"]
    assert acts[6] == {"type": "configure_dock", "items": ["Safari"]}
    assert names(r.out_json()) == ["system"]


def test_module_os_excludes_its_preferences(rig, cfg):
    write(cfg, "lin/config.yaml", module_yaml("linux"))
    write_prefs(cfg, "lin/prefs.yaml", [pref("a")])
    r = rig("plan", cfg, "--os", "macos")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _validate(rig, cfg):
    r = rig("validate", cfg)
    return r, r.out_json()


def test_valid_prefs_and_dock(rig, cfg):
    write(cfg, "sys/preferences.yaml", FULL_PREF)
    write(cfg, "d/dock.yaml", dock_yaml())
    r, p = _validate(rig, cfg)
    assert r.code == 0, r.stdout
    assert p["valid"] is True
    assert file_valid(p, "sys/preferences.yaml") is True
    assert file_valid(p, "d/dock.yaml") is True


def test_unrecognized_schema_still_error(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "1"\nschema: "widget"\n')
    r, p = _validate(rig, cfg)
    assert r.code == 1
    errs = file_errors(p, "m/config.yaml")
    assert any("schema" in e and "'widget'" in e for e in errs)


def test_bad_value_type(rig, cfg):
    write_prefs(cfg, "s/prefs.yaml", [pref("a"), pref("b", value_type="boolean")])
    r, p = _validate(rig, cfg)
    assert r.code == 1
    assert ("preferences[1].value_type: must be 'bool', 'int', 'string', or "
            "'float', got 'boolean'") in file_errors(p, "s/prefs.yaml")


def test_unknown_min_version(rig, cfg):
    write_prefs(cfg, "s/prefs.yaml", [pref("a", min_version="leopard")])
    r, p = _validate(rig, cfg)
    assert r.code == 1
    assert "preferences[0].min_version: unknown version 'leopard'" in \
        file_errors(p, "s/prefs.yaml")


def test_unknown_max_version(rig, cfg):
    write_prefs(cfg, "s/prefs.yaml",
                [pref("a"), pref("b"), pref("c", max_version="sequoia")])
    r, p = _validate(rig, cfg)
    assert r.code == 1
    assert "preferences[2].max_version: unknown version 'sequoia'" in \
        file_errors(p, "s/prefs.yaml")


def test_min_later_than_max(rig, cfg):
    write_prefs(cfg, "s/prefs.yaml",
                [pref("c", min_version="sonoma", max_version="mojave")])
    r, p = _validate(rig, cfg)
    assert r.code == 1
    assert "preferences[0]: min_version 'sonoma' is later than max_version 'mojave'" \
        in file_errors(p, "s/prefs.yaml")


def test_min_equal_max_valid(rig, cfg):
    write_prefs(cfg, "s/prefs.yaml",
                [pref("c", min_version="catalina", max_version="catalina")])
    r, p = _validate(rig, cfg)
    assert r.code == 0, r.stdout
    r = rig("plan", cfg, "--os-version", "catalina")
    assert [a["name"] for a in mod_actions(r.out_json(), "s")] == ["c"]
    r = rig("plan", cfg, "--os-version", "big_sur")
    assert mod_actions(r.out_json(), "s") == []


@pytest.mark.parametrize("field", ["name", "domain", "key", "value",
                                   "value_type", "apply_command"])
def test_required_preference_fields(rig, cfg, field):
    write_prefs(cfg, "s/prefs.yaml", [pref("ok"), pref("x", **{field: MISSING})])
    r, p = _validate(rig, cfg)
    assert r.code == 1
    errs = file_errors(p, "s/prefs.yaml")
    assert any("preferences[1]" in e and field in e for e in errs), errs


def test_optional_preference_fields_absent_valid(rig, cfg):
    write_prefs(cfg, "s/prefs.yaml", [pref("ok")])
    r, p = _validate(rig, cfg)
    assert r.code == 0, r.stdout


@pytest.mark.parametrize("os_line", [None, "linux"])
def test_dock_os_required_macos(rig, cfg, os_line):
    write(cfg, "d/dock.yaml", dock_yaml(os_name=os_line))
    r, p = _validate(rig, cfg)
    assert r.code == 1
    assert "dock: 'os' is required and must be 'macos'" in file_errors(p, "d/dock.yaml")


@pytest.mark.parametrize("items", [
    "items: []\n",
    "items: Safari\n",
    "items:\n  - Safari\n  - 3\n",
    "",
])
def test_dock_items_invalid(rig, cfg, items):
    write(cfg, "d/dock.yaml", 'version: "1"\nschema: "dock"\nos: macos\n' + items)
    r, p = _validate(rig, cfg)
    assert r.code == 1
    errs = file_errors(p, "d/dock.yaml")
    assert any("items" in e for e in errs), errs


MULTI_DOCK = "multiple 'dock' schemas found — only one is allowed"


def test_multiple_dock_configs(rig, cfg):
    write(cfg, "a/dock.yaml", dock_yaml())
    write(cfg, "b/dock.yaml", dock_yaml())
    r, p = _validate(rig, cfg)
    assert r.code == 1
    assert p["valid"] is False
    flagged = [f["path"] for f in p["files"]
               if not f["valid"] and MULTI_DOCK in f["errors"]]
    assert flagged, p
    assert set(flagged) <= {"a/dock.yaml", "b/dock.yaml"}


def test_multiple_dock_fails_plan_even_with_filters(rig, cfg):
    write(cfg, "a/dock.yaml", dock_yaml())
    write(cfg, "b/dock.yaml", dock_yaml())
    write(cfg, "lin/config.yaml", module_yaml("linux"))
    v = rig("validate", cfg)
    for extra in (["--os", "linux"], ["--module", "lin"]):
        r = rig("plan", cfg, *extra)
        assert r.code == 1
        assert r.stdout.strip() == ""
        e = r.err_json()
        assert e["error"] == "validation_failed"
        assert e["details"] == v.out_json()


def test_invalid_pref_fails_plan_even_when_filtered(rig, cfg):
    write_prefs(cfg, "s/prefs.yaml", [pref("a", value_type="nope")])
    write(cfg, "m/config.yaml", module_yaml())
    r = rig("plan", cfg, "--module", "m")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


# --------------------------------------------------------------------------
# Conflict detection
# --------------------------------------------------------------------------

def test_conflict_across_modules(rig, cfg, home):
    write(cfg, "git/config.yaml", module_yaml(
        actions="  - type: link\n    source: gitconfig\n    destination: ~/.gitconfig\n"))
    write(cfg, "git/gitconfig", "")
    write(cfg, "tools/config.yaml", module_yaml(
        actions="  - type: copy\n    source: gitconfig\n    destination: ~/.gitconfig\n"))
    write(cfg, "tools/gitconfig", "")
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "conflict", "conflicts": [{
        "destination": f"{home}/.gitconfig",
        "sources": [
            {"module": "git", "type": "link", "source": str(cfg / "git" / "gitconfig")},
            {"module": "tools", "type": "copy", "source": str(cfg / "tools" / "gitconfig")},
        ],
    }]}


def test_conflict_within_module_and_via_hidden(rig, cfg, home):
    write(cfg, "m/config.yaml", module_yaml(actions=(
        "  - type: link\n    source: b\n    destination: ~/vimrc\n    hidden: true\n"
        "  - type: copy\n    source: a\n    destination: ~/.vimrc\n"
    )))
    write(cfg, "m/a", "")
    write(cfg, "m/b", "")
    r = rig("plan", cfg)
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "conflict"
    assert e["conflicts"] == [{
        "destination": f"{home}/.vimrc",
        "sources": [
            {"module": "m", "type": "copy", "source": str(cfg / "m" / "a")},
            {"module": "m", "type": "link", "source": str(cfg / "m" / "b")},
        ],
    }]


def test_conflict_same_source_sorted_by_type(rig, cfg):
    write(cfg, "m/config.yaml", module_yaml(actions=(
        "  - type: link\n    source: a\n    destination: /opt/x\n"
        "  - type: copy\n    source: a\n    destination: /opt/x\n"
    )))
    write(cfg, "m/a", "")
    r = rig("plan", cfg)
    assert r.code == 1
    (c,) = r.err_json()["conflicts"]
    assert [s["type"] for s in c["sources"]] == ["copy", "link"]


def test_conflicts_sorted_by_destination_and_sources(rig, cfg, home):
    write(cfg, "zz/config.yaml", module_yaml(actions=(
        "  - type: copy\n    source: f\n    destination: /opt/b\n"
        "  - type: link\n    source: f\n    destination: /opt/a\n"
    )))
    write(cfg, "zz/f", "")
    write(cfg, "aa/config.yaml", module_yaml(actions=(
        "  - type: link\n    source: g\n    destination: /opt/b\n"
        "  - type: copy\n    source: g\n    destination: /opt/a\n"
        "  - type: link\n    source: g\n    destination: /opt/unique\n"
    )))
    write(cfg, "aa/g", "")
    write(cfg, "mm/config.yaml", module_yaml(actions=(
        "  - type: copy\n    source: h\n    destination: /opt/a\n"
    )))
    write(cfg, "mm/h", "")
    r = rig("plan", cfg)
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "conflict"
    assert [c["destination"] for c in e["conflicts"]] == ["/opt/a", "/opt/b"]
    assert [s["module"] for s in e["conflicts"][0]["sources"]] == ["aa", "mm", "zz"]
    assert [s["module"] for s in e["conflicts"][1]["sources"]] == ["aa", "zz"]
    assert e["conflicts"][1]["sources"][0] == {
        "module": "aa", "type": "link", "source": str(cfg / "aa" / "g")}


def test_conflict_from_wildcard(rig, cfg, home):
    write(cfg, "dots/config.yaml", module_yaml(
        actions='  - type: link\n    source: "*"\n    destination: ~/\n'))
    write(cfg, "dots/zshrc", "")
    write(cfg, "zsh/config.yaml", module_yaml(
        actions="  - type: copy\n    source: rc\n    destination: ~/zshrc\n"))
    write(cfg, "zsh/rc", "")
    r = rig("plan", cfg)
    assert r.code == 1
    e = r.err_json()
    assert e["conflicts"][0]["destination"] == f"{home}/zshrc"
    assert len(e["conflicts"]) == 1


def test_run_does_not_conflict(rig, cfg):
    write(cfg, "a/config.yaml", module_yaml(actions=(
        "  - type: run\n    source: s.sh\n    destination: /opt/x\n"
        "  - type: run\n    source: s.sh\n"
    )))
    write(cfg, "a/s.sh", "")
    write(cfg, "b/config.yaml", module_yaml(actions=(
        "  - type: link\n    source: f\n    destination: /opt/x\n"
    )))
    write(cfg, "b/f", "")
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr


def test_non_file_actions_do_not_conflict(rig, cfg):
    write(cfg, "a/config.yaml", module_yaml("macos", "brew", ["git"]))
    write(cfg, "b/config.yaml", module_yaml("macos", "brew", ["git"]))
    write_prefs(cfg, "a/prefs.yaml", [pref("x")])
    write_prefs(cfg, "b/prefs.yaml", [pref("x")])
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["a", "b"]


def test_conflict_avoided_by_module_filter(rig, cfg):
    for m in ("a", "b"):
        write(cfg, f"{m}/config.yaml", module_yaml(
            actions="  - type: link\n    source: f\n    destination: /opt/x\n"))
        write(cfg, f"{m}/f", "")
    assert rig("plan", cfg).code == 1
    r = rig("plan", cfg, "--module", "a")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["a"]


def test_conflict_avoided_by_os_filter(rig, cfg):
    write(cfg, "a/config.yaml", module_yaml("macos", actions=(
        "  - type: link\n    source: f\n    destination: /opt/x\n")))
    write(cfg, "a/f", "")
    write(cfg, "b/config.yaml", module_yaml("linux", actions=(
        "  - type: copy\n    source: f\n    destination: /opt/x\n")))
    write(cfg, "b/f", "")
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"
    r = rig("plan", cfg, "--os", "linux")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["b"]
