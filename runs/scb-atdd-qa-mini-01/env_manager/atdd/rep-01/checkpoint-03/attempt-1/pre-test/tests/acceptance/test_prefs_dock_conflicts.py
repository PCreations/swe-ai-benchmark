"""Acceptance tests: preferences schema, dock schema, OS version filter, conflicts."""

import pytest

from conftest import write

MOD = 'version: "1"\nschema: "module"\n'
PREFS = 'version: "1"\nschema: "preferences"\n'
DOCK = 'version: "1"\nschema: "dock"\n'

VERSIONS = [
    "yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
    "catalina", "big_sur", "monterey", "ventura", "sonoma",
]


def pref(name, extra="", key=None):
    key = key or name.replace(" ", "-")
    return (
        f'  - name: "{name}"\n'
        "    domain: com.apple.dock\n"
        f"    key: {key}\n"
        "    value: false\n"
        "    value_type: bool\n"
        f'    apply_command: "defaults write com.apple.dock {key} -bool false"\n'
        + extra
    )


def pref_action(name, key=None, **extra):
    key = key or name.replace(" ", "-")
    a = {
        "type": "set_preference",
        "name": name,
        "domain": "com.apple.dock",
        "key": key,
        "value": False,
        "value_type": "bool",
        "apply_command": f"defaults write com.apple.dock {key} -bool false",
    }
    a.update(extra)
    return a


def errors_of(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    entry = matches[0]
    assert entry["valid"] is False, payload
    return entry["errors"]


def plan_ok(r):
    assert r.code == 0, r.stderr
    return r.out_json()


# --------------------------------------------------------------------------
# preferences schema / set_preference
# --------------------------------------------------------------------------

def test_spec_example(rig, tree):
    write(tree, "system/module.yaml", MOD + """os:
  name: macos
  package_manager: brew
  packages:
    - dockutil
""")
    write(tree, "system/preferences.yaml", PREFS + """preferences:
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
""")
    v = rig("validate", tree)
    assert v.code == 0, v.stdout
    assert v.out_json() == {
        "valid": True,
        "files": [
            {"path": "system/module.yaml", "valid": True},
            {"path": "system/preferences.yaml", "valid": True},
        ],
    }
    r = rig("plan", tree, "--os", "macos", "--os-version", "catalina")
    assert plan_ok(r) == {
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


def test_full_preference_action_fields(rig, tree):
    write(tree, "prefs/preferences.yaml", PREFS + """preferences:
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
    assert plan_ok(rig("plan", tree)) == {
        "modules": [
            {
                "name": "prefs",
                "actions": [
                    {
                        "type": "set_preference",
                        "name": "Disable dock auto-rearranging",
                        "domain": "com.apple.dock",
                        "key": "mru-spaces",
                        "value": False,
                        "value_type": "bool",
                        "apply_command": "defaults write com.apple.dock mru-spaces -bool false",
                        "check_command": "defaults read com.apple.dock mru-spaces",
                        "expected_state": "0",
                    }
                ],
            }
        ]
    }


def test_check_command_without_expected_state(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n"
          + pref("a", '    check_command: "defaults read com.apple.dock a"\n'))
    acts = plan_ok(rig("plan", tree))["modules"][0]["actions"]
    assert acts == [pref_action("a", check_command="defaults read com.apple.dock a")]
    assert "expected_state" not in acts[0]


def test_values_preserved_exactly(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + """preferences:
  - name: i
    domain: d
    key: k1
    value: 42
    value_type: int
    apply_command: c1
  - name: f
    domain: d
    key: k2
    value: 1.5
    value_type: float
    apply_command: c2
  - name: s
    domain: d
    key: k3
    value: "0"
    value_type: string
    apply_command: c3
  - name: b
    domain: d
    key: k4
    value: true
    value_type: bool
    apply_command: c4
""")
    acts = plan_ok(rig("plan", tree))["modules"][0]["actions"]
    assert [(a["name"], a["value"], a["value_type"]) for a in acts] == [
        ("i", 42, "int"), ("f", 1.5, "float"), ("s", "0", "string"), ("b", True, "bool"),
    ]
    assert isinstance(acts[0]["value"], int) and not isinstance(acts[0]["value"], bool)
    assert isinstance(acts[2]["value"], str)


def test_preferences_json_config(rig, tree):
    import json
    write(tree, "p/prefs.json", json.dumps({
        "version": "1", "schema": "preferences",
        "preferences": [{"name": "n", "domain": "d", "key": "k", "value": "v",
                         "value_type": "string", "apply_command": "c"}],
    }))
    assert plan_ok(rig("plan", tree)) == {"modules": [{"name": "p", "actions": [
        {"type": "set_preference", "name": "n", "domain": "d", "key": "k",
         "value": "v", "value_type": "string", "apply_command": "c"}]}]}


def test_enabled_false_omitted_and_order_preserved(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n"
          + pref("zeta") + pref("disabled", "    enabled: false\n") + pref("alpha", "    enabled: true\n"))
    acts = plan_ok(rig("plan", tree))["modules"][0]["actions"]
    assert acts == [pref_action("zeta"), pref_action("alpha")]


def test_no_os_version_includes_all_enabled(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n"
          + pref("old", "    max_version: sierra\n")
          + pref("new", "    min_version: sonoma\n"))
    acts = plan_ok(rig("plan", tree))["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["old", "new"]
    assert "min_version" not in acts[0] and "max_version" not in acts[0]


@pytest.mark.parametrize("version", VERSIONS)
def test_os_version_range_inclusive(rig, tree, version):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n"
          + pref("ranged", "    min_version: mojave\n    max_version: ventura\n")
          + pref("from", "    min_version: catalina\n")
          + pref("until", "    max_version: high_sierra\n")
          + pref("any"))
    acts = plan_ok(rig("plan", tree, "--os-version", version))["modules"][0]["actions"]
    idx = VERSIONS.index(version)
    expected = []
    if VERSIONS.index("mojave") <= idx <= VERSIONS.index("ventura"):
        expected.append("ranged")
    if idx >= VERSIONS.index("catalina"):
        expected.append("from")
    if idx <= VERSIONS.index("high_sierra"):
        expected.append("until")
    expected.append("any")
    assert [a["name"] for a in acts] == expected


def test_same_min_and_max_version(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n"
          + pref("only", "    min_version: big_sur\n    max_version: big_sur\n"))
    assert len(plan_ok(rig("plan", tree, "--os-version", "big_sur"))["modules"][0]["actions"]) == 1
    assert plan_ok(rig("plan", tree, "--os-version", "monterey"))["modules"][0]["actions"] == []


def test_os_version_filters_all_module_still_present(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n"
          + pref("x", "    min_version: sonoma\n"))
    assert plan_ok(rig("plan", tree, "--os-version", "sierra")) == {
        "modules": [{"name": "p", "actions": []}]
    }


def test_all_disabled_module_still_present(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n" + pref("x", "    enabled: false\n"))
    assert plan_ok(rig("plan", tree)) == {"modules": [{"name": "p", "actions": []}]}


def test_unknown_os_version(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n" + pref("x"))
    r = rig("plan", tree, "--os-version", "tiger")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "unknown_os_version", "details": "unknown version 'tiger'"}


def test_os_version_does_not_affect_other_actions(rig, tree):
    write(tree, "m/config.yaml", MOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [git]\n")
    assert plan_ok(rig("plan", tree, "--os-version", "yosemite")) == {
        "modules": [{"name": "m", "actions": [
            {"type": "install_package", "manager": "brew", "package": "git"}]}]
    }


def test_preferences_follow_module_os_filter(rig, tree):
    write(tree, "sys/config.yaml", MOD + "os:\n  name: macos\n")
    write(tree, "sys/preferences.yaml", PREFS + "preferences:\n" + pref("x"))
    assert plan_ok(rig("plan", tree, "--os", "linux")) == {"modules": []}
    assert plan_ok(rig("plan", tree, "--os", "macos")) == {
        "modules": [{"name": "sys", "actions": [pref_action("x")]}]
    }


def test_preferences_module_filter(rig, tree):
    write(tree, "a/preferences.yaml", PREFS + "preferences:\n" + pref("x"))
    write(tree, "b/preferences.yaml", PREFS + "preferences:\n" + pref("y"))
    assert plan_ok(rig("plan", tree, "--module", "b")) == {
        "modules": [{"name": "b", "actions": [pref_action("y")]}]
    }


# --------------------------------------------------------------------------
# dock schema / configure_dock
# --------------------------------------------------------------------------

DOCK_BODY = DOCK + """os: macos
items:
  - Launchpad
  - Safari
  - Firefox
  - iTerm
  - System Preferences
"""
DOCK_ITEMS = ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"]


def test_dock_only_module(rig, tree):
    write(tree, "dock/dock.yaml", DOCK_BODY)
    v = rig("validate", tree)
    assert v.code == 0, v.stdout
    assert v.out_json() == {"valid": True, "files": [{"path": "dock/dock.yaml", "valid": True}]}
    expected = {"modules": [{"name": "dock", "actions": [
        {"type": "configure_dock", "items": DOCK_ITEMS}]}]}
    assert plan_ok(rig("plan", tree)) == expected
    assert plan_ok(rig("plan", tree, "--os", "macos")) == expected


def test_dock_only_module_excluded_by_os_linux(rig, tree):
    write(tree, "dock/dock.yaml", DOCK_BODY)
    write(tree, "other/config.yaml", MOD)
    assert plan_ok(rig("plan", tree, "--os", "linux")) == {
        "modules": [{"name": "other", "actions": []}]
    }


def test_dock_module_filter(rig, tree):
    write(tree, "dock/dock.yaml", DOCK_BODY)
    write(tree, "other/config.yaml", MOD)
    assert plan_ok(rig("plan", tree, "--module", "other")) == {
        "modules": [{"name": "other", "actions": []}]
    }


def test_action_ordering_in_module(rig, tree, home):
    write(tree, "sys/config.yaml", MOD + """os:
  name: macos
  package_manager: brew
  packages: [zz, dockutil]
  applications: [slack, alfred]
actions:
  - type: link
    source: rc
    destination: ~/.rc
""")
    write(tree, "sys/rc", "x")
    write(tree, "sys/dock.yaml", DOCK_BODY)
    write(tree, "sys/prefs.yaml", PREFS + "preferences:\n" + pref("second") + pref("first"))
    m = tree / "sys"
    assert plan_ok(rig("plan", tree, "--os", "macos")) == {
        "modules": [{"name": "sys", "actions": [
            {"type": "install_package", "manager": "brew", "package": "dockutil"},
            {"type": "install_package", "manager": "brew", "package": "zz"},
            {"type": "install_application", "manager": "brew", "application": "alfred"},
            {"type": "install_application", "manager": "brew", "application": "slack"},
            {"type": "link", "source": str(m / "rc"), "destination": f"{home}/.rc", "elevated": False},
            pref_action("second"),
            pref_action("first"),
            {"type": "configure_dock", "items": DOCK_ITEMS},
        ]}]
    }


def test_modules_sorted_with_new_schemas(rig, tree):
    write(tree, "zz/dock.yaml", DOCK_BODY)
    write(tree, "mm/preferences.yaml", PREFS + "preferences:\n" + pref("x"))
    write(tree, "aa/config.yaml", MOD)
    assert [m["name"] for m in plan_ok(rig("plan", tree))["modules"]] == ["aa", "mm", "zz"]


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _validate_errs(rig, tree, path):
    r = rig("validate", tree)
    assert r.code == 1, r.stdout
    payload = r.out_json()
    assert payload["valid"] is False
    return errors_of(payload, path)


def test_unrecognized_schema_message(rig, tree):
    write(tree, "x/config.yaml", 'version: "1"\nschema: "profile"\n')
    errs = _validate_errs(rig, tree, "x/config.yaml")
    assert "schema: unrecognized schema 'profile'" in errs


def test_invalid_value_type(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n" + pref("ok")
          + pref("bad").replace("value_type: bool", "value_type: boolean"))
    errs = _validate_errs(rig, tree, "p/preferences.yaml")
    assert "preferences[1].value_type: must be 'bool', 'int', 'string', or 'float', got 'boolean'" in errs


def test_unknown_min_and_max_version(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n"
          + pref("a", "    min_version: tiger\n")
          + pref("b", "    max_version: leopard\n"))
    errs = _validate_errs(rig, tree, "p/preferences.yaml")
    assert "preferences[0].min_version: unknown version 'tiger'" in errs
    assert "preferences[1].max_version: unknown version 'leopard'" in errs


def test_min_later_than_max(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n"
          + pref("a", "    min_version: ventura\n    max_version: mojave\n"))
    errs = _validate_errs(rig, tree, "p/preferences.yaml")
    assert "preferences[0]: min_version 'ventura' is later than max_version 'mojave'" in errs


@pytest.mark.parametrize("field", ["name", "domain", "key", "value", "value_type", "apply_command"])
def test_missing_required_preference_field(rig, tree, field):
    lines = [ln for ln in pref("a").splitlines(keepends=True)]
    body = "".join(
        ln for ln in lines
        if not ln.strip().lstrip("- ").startswith(field + ":")
    )
    if field == "name":
        body = body.replace("    domain:", "  - domain:", 1)
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n" + body)
    errs = _validate_errs(rig, tree, "p/preferences.yaml")
    assert any(f"preferences[0].{field}" in e for e in errs), errs


def test_validation_errors_fail_plan(rig, tree):
    write(tree, "p/preferences.yaml", PREFS + "preferences:\n"
          + pref("a", "    min_version: tiger\n"))
    r = rig("plan", tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == rig("validate", tree).out_json()


@pytest.mark.parametrize("os_line", ["", "os: linux\n", "os:\n  name: macos\n"])
def test_dock_os_required_macos(rig, tree, os_line):
    write(tree, "d/dock.yaml", DOCK + os_line + "items: [Safari]\n")
    errs = _validate_errs(rig, tree, "d/dock.yaml")
    assert "dock: 'os' is required and must be 'macos'" in errs


@pytest.mark.parametrize("items", ["", "items: []\n", "items: Safari\n", "items: [Safari, 3]\n"])
def test_dock_items_invalid(rig, tree, items):
    write(tree, "d/dock.yaml", DOCK + "os: macos\n" + items)
    errs = _validate_errs(rig, tree, "d/dock.yaml")
    assert any("items" in e for e in errs), errs


def test_multiple_dock_configs(rig, tree):
    write(tree, "a/dock.yaml", DOCK_BODY)
    write(tree, "b/c/dock.yml", DOCK_BODY)
    write(tree, "ok/config.yaml", MOD)
    r = rig("validate", tree)
    assert r.code == 1
    payload = r.out_json()
    msg = "multiple 'dock' schemas found — only one is allowed"
    assert msg in errors_of(payload, "a/dock.yaml")
    assert msg in errors_of(payload, "b/c/dock.yml")
    ok = [f for f in payload["files"] if f["path"] == "ok/config.yaml"][0]
    assert ok == {"path": "ok/config.yaml", "valid": True}


@pytest.mark.parametrize("args", [["--os", "linux"], ["--module", "ok"], []])
def test_multiple_dock_configs_fail_plan_despite_filters(rig, tree, args):
    write(tree, "a/dock.yaml", DOCK_BODY)
    write(tree, "b/dock.yaml", DOCK_BODY)
    write(tree, "ok/config.yaml", MOD)
    r = rig("plan", tree, *args)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == rig("validate", tree).out_json()


def test_invalid_config_excluded_by_filter_still_fails(rig, tree):
    write(tree, "mac/config.yaml", MOD + "os:\n  name: macos\n")
    write(tree, "mac/preferences.yaml", PREFS + "preferences:\n"
          + pref("a").replace("value_type: bool", "value_type: list"))
    write(tree, "lin/config.yaml", MOD + "os:\n  name: linux\n")
    r = rig("plan", tree, "--os", "linux", "--module", "lin")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


# --------------------------------------------------------------------------
# Conflict detection
# --------------------------------------------------------------------------

def test_cross_module_conflict(rig, tree, home):
    write(tree, "git/config.yaml", MOD + "actions:\n  - type: link\n    source: gitconfig\n    destination: ~/.gitconfig\n")
    write(tree, "tools/config.yaml", MOD + "actions:\n  - type: copy\n    source: gitconfig\n    destination: ~/.gitconfig\n")
    write(tree, "git/gitconfig", "x")
    write(tree, "tools/gitconfig", "x")
    r = rig("plan", tree)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {
        "error": "conflict",
        "conflicts": [
            {
                "destination": f"{home}/.gitconfig",
                "sources": [
                    {"module": "git", "type": "link", "source": str(tree / "git" / "gitconfig")},
                    {"module": "tools", "type": "copy", "source": str(tree / "tools" / "gitconfig")},
                ],
            }
        ],
    }


def test_conflict_tilde_vs_absolute_and_hidden(rig, tree, home):
    write(tree, "a/config.yaml", MOD + f"actions:\n  - type: link\n    source: rc\n    destination: {home}/.rc\n")
    write(tree, "b/config.yaml", MOD + "actions:\n  - type: link\n    source: rc\n    destination: ~/rc\n    hidden: true\n")
    write(tree, "a/rc", "x")
    write(tree, "b/rc", "x")
    r = rig("plan", tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert [c["destination"] for c in err["conflicts"]] == [f"{home}/.rc"]


def test_conflict_within_module_and_sorting(rig, tree):
    write(tree, "zm/config.yaml", MOD + """actions:
  - type: copy
    source: b
    destination: /opt/z
  - type: link
    source: a
    destination: /opt/z
  - type: link
    source: a
    destination: /opt/a
""")
    write(tree, "am/config.yaml", MOD + """actions:
  - type: copy
    source: x
    destination: /opt/a
  - type: link
    source: x
    destination: /opt/ok
""")
    for f in ("zm/a", "zm/b", "am/x"):
        write(tree, f, "x")
    r = rig("plan", tree)
    assert r.code == 1
    assert r.err_json() == {
        "error": "conflict",
        "conflicts": [
            {
                "destination": "/opt/a",
                "sources": [
                    {"module": "am", "type": "copy", "source": str(tree / "am" / "x")},
                    {"module": "zm", "type": "link", "source": str(tree / "zm" / "a")},
                ],
            },
            {
                "destination": "/opt/z",
                "sources": [
                    {"module": "zm", "type": "link", "source": str(tree / "zm" / "a")},
                    {"module": "zm", "type": "copy", "source": str(tree / "zm" / "b")},
                ],
            },
        ],
    }


def test_sources_sorted_by_type_last(rig, tree):
    write(tree, "m/config.yaml", MOD + """actions:
  - type: link
    source: a
    destination: /opt/x
  - type: copy
    source: a
    destination: /opt/x
""")
    write(tree, "m/a", "x")
    r = rig("plan", tree)
    assert r.code == 1
    assert r.err_json()["conflicts"] == [{
        "destination": "/opt/x",
        "sources": [
            {"module": "m", "type": "copy", "source": str(tree / "m" / "a")},
            {"module": "m", "type": "link", "source": str(tree / "m" / "a")},
        ],
    }]


def test_three_way_conflict(rig, tree):
    for mod in ("c", "a", "b"):
        write(tree, f"{mod}/config.yaml", MOD + "actions:\n  - type: link\n    source: f\n    destination: /etc/f\n")
        write(tree, f"{mod}/f", "x")
    r = rig("plan", tree)
    assert r.code == 1
    c = r.err_json()["conflicts"]
    assert len(c) == 1
    assert [s["module"] for s in c[0]["sources"]] == ["a", "b", "c"]


def test_wildcard_conflict(rig, tree, home):
    write(tree, "a/config.yaml", MOD + 'actions:\n  - type: copy\n    source: "*"\n    destination: ~/cfg/\n')
    write(tree, "a/one", "x")
    write(tree, "b/config.yaml", MOD + "actions:\n  - type: link\n    source: one\n    destination: ~/cfg/one\n")
    write(tree, "b/one", "x")
    r = rig("plan", tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert [c["destination"] for c in err["conflicts"]] == [f"{home}/cfg/one"]


def test_run_actions_do_not_conflict(rig, tree):
    write(tree, "a/config.yaml", MOD + "actions:\n  - type: run\n    source: s.sh\n    destination: /opt/x\n  - type: run\n    source: s.sh\n")
    write(tree, "b/config.yaml", MOD + "actions:\n  - type: run\n    source: s.sh\n    destination: /opt/x\n")
    write(tree, "a/s.sh", "x")
    write(tree, "b/s.sh", "x")
    r = rig("plan", tree)
    assert r.code == 0, r.stderr
    assert len(r.out_json()["modules"]) == 2


def test_run_with_same_destination_as_link_no_conflict(rig, tree):
    write(tree, "a/config.yaml", MOD + "actions:\n  - type: run\n    source: s.sh\n    destination: /opt/x\n  - type: link\n    source: s.sh\n    destination: /opt/x\n")
    write(tree, "a/s.sh", "x")
    assert plan_ok(rig("plan", tree))["modules"][0]["actions"][1]["destination"] == "/opt/x"


def test_duplicate_packages_and_prefs_do_not_conflict(rig, tree):
    write(tree, "a/config.yaml", MOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [git]\n")
    write(tree, "b/config.yaml", MOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [git]\n")
    write(tree, "a/preferences.yaml", PREFS + "preferences:\n" + pref("x"))
    write(tree, "b/preferences.yaml", PREFS + "preferences:\n" + pref("x"))
    r = rig("plan", tree)
    assert r.code == 0, r.stderr


def _conflict_tree(tree):
    write(tree, "mac/config.yaml", MOD + "os:\n  name: macos\nactions:\n  - type: link\n    source: f\n    destination: /etc/f\n")
    write(tree, "lin/config.yaml", MOD + "os:\n  name: linux\nactions:\n  - type: copy\n    source: f\n    destination: /etc/f\n")
    write(tree, "mac/f", "x")
    write(tree, "lin/f", "x")


def test_conflict_avoided_by_os_filter(rig, tree):
    _conflict_tree(tree)
    assert rig("plan", tree).code == 1
    assert rig("plan", tree).err_json()["error"] == "conflict"
    assert [m["name"] for m in plan_ok(rig("plan", tree, "--os", "linux"))["modules"]] == ["lin"]
    assert [m["name"] for m in plan_ok(rig("plan", tree, "--os", "macos"))["modules"]] == ["mac"]


def test_conflict_avoided_by_module_filter(rig, tree):
    _conflict_tree(tree)
    assert [m["name"] for m in plan_ok(rig("plan", tree, "--module", "mac"))["modules"]] == ["mac"]
    r = rig("plan", tree, "--module", "mac", "lin")
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"


def test_validate_does_not_report_conflicts(rig, tree):
    _conflict_tree(tree)
    r = rig("validate", tree)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True
