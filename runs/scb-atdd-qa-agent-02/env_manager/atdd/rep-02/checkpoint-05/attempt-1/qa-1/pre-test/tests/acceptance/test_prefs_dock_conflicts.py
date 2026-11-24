"""Acceptance tests: preferences schema, dock schema, --os-version, conflicts."""
import pytest

from helpers import FAKE_HOME, errors_text, file_entry, run_rig

VERSIONS = [
    "yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
    "catalina", "big_sur", "monterey", "ventura", "sonoma",
]


def plan(tree, *extra):
    return run_rig("plan", tree.root, *extra)


def ok_plan(tree, *extra):
    r = plan(tree, *extra)
    assert r.code == 0, r.stderr
    return r.out_json()


def validate(tree):
    return run_rig("validate", tree.root)


def pref(name="P", **over):
    p = {
        "name": name,
        "domain": "com.apple.dock",
        "key": "k-" + name,
        "value": False,
        "value_type": "bool",
        "apply_command": f"defaults write com.apple.dock k-{name} -bool false",
    }
    p.update(over)
    return p


def write_prefs(tree, rel, prefs):
    return tree.write(rel, {"version": "1", "schema": "preferences", "preferences": prefs})


def write_dock(tree, rel, items=("Safari",), **over):
    data = {"version": "1", "schema": "dock", "os": "macos", "items": list(items)}
    data.update(over)
    for k, v in list(data.items()):
        if v is None:
            del data[k]
    return tree.write(rel, data)


def pref_action(p):
    out = {"type": "set_preference"}
    for k in ("name", "domain", "key", "value", "value_type", "apply_command",
              "check_command", "expected_state"):
        if k in p:
            out[k] = p[k]
    return out


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------

SPEC_MODULE = '''version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - dockutil
'''

SPEC_PREFS = '''version: "1"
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
'''


def test_spec_example(tree):
    tree.write("system/module.yaml", SPEC_MODULE)
    tree.write("system/preferences.yaml", SPEC_PREFS)
    p = ok_plan(tree, "--os", "macos", "--os-version", "catalina")
    assert p == {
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


def test_spec_example_validates(tree):
    tree.write("system/module.yaml", SPEC_MODULE)
    tree.write("system/preferences.yaml", SPEC_PREFS)
    r = validate(tree)
    assert r.code == 0, r.stdout
    out = r.out_json()
    assert out["valid"] is True
    assert file_entry(out, "system/preferences.yaml")["valid"] is True


# ---------------------------------------------------------------------------
# set_preference action shape
# ---------------------------------------------------------------------------

def test_full_preference_action_yaml(tree):
    tree.write(
        "sys/prefs.yaml",
        '''version: "1"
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
''',
    )
    p = ok_plan(tree)
    assert p == {"modules": [{"name": "sys", "actions": [{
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


def test_preference_without_check_command_omits_both(tree):
    write_prefs(tree, "sys/p.json", [pref("A", expected_state="1")])
    act = ok_plan(tree)["modules"][0]["actions"][0]
    assert "check_command" not in act
    assert "expected_state" not in act


def test_preference_check_without_expected_state(tree):
    write_prefs(tree, "sys/p.json", [pref("A", check_command="defaults read x y")])
    act = ok_plan(tree)["modules"][0]["actions"][0]
    assert act["check_command"] == "defaults read x y"
    assert "expected_state" not in act


@pytest.mark.parametrize("value,vtype", [
    (False, "bool"), (True, "bool"), (42, "int"), ("YES", "string"),
    (1.5, "float"), ("0", "int"),
])
def test_value_and_type_preserved(tree, value, vtype):
    write_prefs(tree, "sys/p.json", [pref("A", value=value, value_type=vtype)])
    act = ok_plan(tree)["modules"][0]["actions"][0]
    assert act["value"] == value
    assert type(act["value"]) is type(value)
    assert act["value_type"] == vtype


def test_preferences_keep_list_order(tree):
    prefs = [pref("Zeta"), pref("Alpha"), pref("Mid")]
    write_prefs(tree, "sys/p.json", prefs)
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert acts == [pref_action(x) for x in prefs]


def test_disabled_preference_omitted(tree):
    prefs = [pref("A"), pref("B", enabled=False), pref("C", enabled=True)]
    write_prefs(tree, "sys/p.json", prefs)
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["A", "C"]


def test_preferences_only_module_appears(tree):
    write_prefs(tree, "zz/p.json", [pref("A")])
    tree.mod("aa/c.json")
    p = ok_plan(tree)
    assert [m["name"] for m in p["modules"]] == ["aa", "zz"]
    assert p["modules"][1]["actions"] == [pref_action(pref("A"))]


def test_preferences_only_all_disabled_module_appears_empty(tree):
    write_prefs(tree, "sys/p.json", [pref("A", enabled=False)])
    p = ok_plan(tree)
    assert p == {"modules": [{"name": "sys", "actions": []}]}


def test_preferences_and_module_merge_into_one_module(tree):
    tree.write("sys/vimrc", "x")
    tree.mod("sys/module.json", actions=[
        {"type": "link", "source": "vimrc", "destination": "~/.vimrc"}])
    write_prefs(tree, "sys/prefs.json", [pref("A")])
    p = ok_plan(tree)
    assert [m["name"] for m in p["modules"]] == ["sys"]
    assert [a["type"] for a in p["modules"][0]["actions"]] == ["link", "set_preference"]


def test_nested_preferences_module_name(tree):
    write_prefs(tree, "mac/system/p.yaml".replace(".yaml", ".json"), [pref("A")])
    p = ok_plan(tree)
    assert [m["name"] for m in p["modules"]] == ["mac/system"]


def test_module_filter_applies_to_preferences_module(tree):
    write_prefs(tree, "sys/p.json", [pref("A")])
    tree.mod("other/c.json")
    p = ok_plan(tree, "--module", "other")
    assert [m["name"] for m in p["modules"]] == ["other"]
    p = ok_plan(tree, "--module", "sys")
    assert [m["name"] for m in p["modules"]] == ["sys"]


# ---------------------------------------------------------------------------
# --os-version filtering
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ver,included", [
    ("sierra", False), ("high_sierra", False), ("mojave", True), ("catalina", True),
    ("ventura", True), ("sonoma", False), ("yosemite", False),
])
def test_version_range_inclusive(tree, ver, included):
    write_prefs(tree, "sys/p.json", [pref("A", min_version="mojave", max_version="ventura")])
    acts = ok_plan(tree, "--os-version", ver)["modules"][0]["actions"]
    assert (len(acts) == 1) is included


@pytest.mark.parametrize("ver", VERSIONS)
def test_no_range_eligible_for_any_version(tree, ver):
    write_prefs(tree, "sys/p.json", [pref("A")])
    acts = ok_plan(tree, "--os-version", ver)["modules"][0]["actions"]
    assert len(acts) == 1


def test_only_min_version(tree):
    write_prefs(tree, "sys/p.json", [pref("A", min_version="big_sur")])
    assert ok_plan(tree, "--os-version", "sonoma")["modules"][0]["actions"]
    assert ok_plan(tree, "--os-version", "big_sur")["modules"][0]["actions"]
    assert ok_plan(tree, "--os-version", "catalina")["modules"][0]["actions"] == []


def test_only_max_version(tree):
    write_prefs(tree, "sys/p.json", [pref("A", max_version="sierra")])
    assert ok_plan(tree, "--os-version", "yosemite")["modules"][0]["actions"]
    assert ok_plan(tree, "--os-version", "sierra")["modules"][0]["actions"]
    assert ok_plan(tree, "--os-version", "high_sierra")["modules"][0]["actions"] == []


def test_min_equals_max(tree):
    write_prefs(tree, "sys/p.json", [pref("A", min_version="monterey", max_version="monterey")])
    assert ok_plan(tree, "--os-version", "monterey")["modules"][0]["actions"]
    assert ok_plan(tree, "--os-version", "big_sur")["modules"][0]["actions"] == []
    assert ok_plan(tree, "--os-version", "ventura")["modules"][0]["actions"] == []


def test_no_os_version_includes_all_enabled(tree):
    prefs = [
        pref("A", min_version="sonoma"),
        pref("B", max_version="yosemite"),
        pref("C", enabled=False),
    ]
    write_prefs(tree, "sys/p.json", prefs)
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["A", "B"]


def test_version_filter_mixed_keeps_order(tree):
    prefs = [
        pref("A", min_version="catalina"),
        pref("B", max_version="sierra"),
        pref("C"),
        pref("D", min_version="mojave", max_version="big_sur"),
    ]
    write_prefs(tree, "sys/p.json", prefs)
    acts = ok_plan(tree, "--os-version", "big_sur")["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["A", "C", "D"]


def test_version_filter_removes_all_module_still_present(tree):
    write_prefs(tree, "sys/p.json", [pref("A", min_version="sonoma")])
    p = ok_plan(tree, "--os-version", "mojave")
    assert p == {"modules": [{"name": "sys", "actions": []}]}


def test_os_version_does_not_affect_other_actions(tree):
    tree.write("m/f", "x")
    tree.mod("m/c.json", os={"name": "macos", "package_manager": "brew", "packages": ["a"]},
             actions=[{"type": "copy", "source": "f", "destination": "/opt/f"}])
    write_dock(tree, "m/dock.json", ["Safari"])
    acts = ok_plan(tree, "--os-version", "yosemite")["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["install_package", "copy", "configure_dock"]


def test_unknown_os_version_error(tree):
    write_prefs(tree, "sys/p.json", [pref("A")])
    r = plan(tree, "--os-version", "tiger")
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "unknown_os_version"
    assert err["details"] == "unknown version 'tiger'"


def test_os_version_combined_with_os_and_module(tree):
    write_prefs(tree, "sys/p.json", [pref("A", min_version="sonoma"), pref("B")])
    tree.mod("lin/c.json", os={"name": "linux"})
    p = ok_plan(tree, "--os", "macos", "--os-version", "ventura", "--module", "sys")
    assert p == {"modules": [{"name": "sys", "actions": [pref_action(pref("B"))]}]}


# ---------------------------------------------------------------------------
# configure_dock
# ---------------------------------------------------------------------------

DOCK_YAML = '''version: "1"
schema: "dock"

os: macos

items:
  - Launchpad
  - Safari
  - Firefox
  - iTerm
  - System Preferences
'''


def test_dock_action_yaml(tree):
    tree.write("dock/dock.yaml", DOCK_YAML)
    p = ok_plan(tree)
    assert p == {"modules": [{"name": "dock", "actions": [{
        "type": "configure_dock",
        "items": ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"],
    }]}]}


def test_dock_preserves_order(tree):
    items = ["Zed", "Firefox", "Safari", "Alpha"]
    write_dock(tree, "d/dock.json", items)
    act = ok_plan(tree)["modules"][0]["actions"][0]
    assert act == {"type": "configure_dock", "items": items}


def test_dock_with_os_macos(tree):
    write_dock(tree, "d/dock.json", ["Safari"])
    p = ok_plan(tree, "--os", "macos")
    assert p == {"modules": [{"name": "d", "actions": [
        {"type": "configure_dock", "items": ["Safari"]}]}]}


def test_dock_only_module_excluded_by_os_linux(tree):
    write_dock(tree, "d/dock.json", ["Safari"])
    tree.mod("other/c.json")
    p = ok_plan(tree, "--os", "linux")
    assert [m["name"] for m in p["modules"]] == ["other"]


def test_dock_in_module_without_os_dropped_by_linux_filter(tree):
    tree.write("m/f", "x")
    tree.mod("m/c.json", actions=[{"type": "copy", "source": "f", "destination": "/opt/f"}])
    write_dock(tree, "m/dock.json", ["Safari"])
    p = ok_plan(tree, "--os", "linux")
    types = [a["type"] for m in p["modules"] for a in m["actions"]]
    assert "configure_dock" not in types


def test_module_filter_on_dock_module(tree):
    write_dock(tree, "d/dock.json", ["Safari"])
    tree.mod("other/c.json")
    assert [m["name"] for m in ok_plan(tree, "--module", "other")["modules"]] == ["other"]
    assert [m["name"] for m in ok_plan(tree, "--module", "d")["modules"]] == ["d"]


# ---------------------------------------------------------------------------
# Action ordering
# ---------------------------------------------------------------------------

def test_full_action_ordering(tree):
    tree.write("sys/b.sh", "x")
    tree.write("sys/a.conf", "x")
    tree.mod(
        "sys/module.json",
        os={"name": "macos", "package_manager": "brew",
            "packages": ["zz", "dockutil"], "applications": ["iterm", "firefox"]},
        actions=[
            {"type": "run", "source": "b.sh"},
            {"type": "link", "source": "a.conf", "destination": "~/.a.conf"},
        ],
    )
    write_prefs(tree, "sys/prefs.json", [pref("Second"), pref("First")])
    write_dock(tree, "sys/dock.json", ["Safari", "Firefox"])
    acts = ok_plan(tree, "--os", "macos")["modules"][0]["actions"]
    assert acts == [
        {"type": "install_package", "manager": "brew", "package": "dockutil"},
        {"type": "install_package", "manager": "brew", "package": "zz"},
        {"type": "install_application", "manager": "brew", "application": "firefox"},
        {"type": "install_application", "manager": "brew", "application": "iterm"},
        {"type": "run", "source": tree.abs("sys/b.sh"), "elevated": False},
        {"type": "link", "source": tree.abs("sys/a.conf"),
         "destination": f"{FAKE_HOME}/.a.conf", "elevated": False},
        pref_action(pref("Second")),
        pref_action(pref("First")),
        {"type": "configure_dock", "items": ["Safari", "Firefox"]},
    ]


def test_dock_and_prefs_only_ordering(tree):
    # file names chosen so dock config sorts before preferences config
    write_dock(tree, "sys/a_dock.json", ["Safari"])
    write_prefs(tree, "sys/z_prefs.json", [pref("A")])
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["set_preference", "configure_dock"]


# ---------------------------------------------------------------------------
# Validation: preferences
# ---------------------------------------------------------------------------

def _pref_errors(tree, prefs):
    write_prefs(tree, "sys/p.json", prefs)
    r = validate(tree)
    assert r.code == 1, r.stdout
    out = r.out_json()
    assert out["valid"] is False
    e = file_entry(out, "sys/p.json")
    assert e["valid"] is False
    return errors_text(e)


def test_preferences_schema_valid(tree):
    write_prefs(tree, "sys/p.json", [pref("A", min_version="mojave", max_version="ventura",
                                          check_command="c", expected_state="1",
                                          enabled=False)])
    r = validate(tree)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


@pytest.mark.parametrize("vt", ["bool", "int", "string", "float"])
def test_value_type_valid(tree, vt):
    write_prefs(tree, "sys/p.json", [pref("A", value_type=vt)])
    r = validate(tree)
    assert r.code == 0, r.stdout


def test_value_type_invalid(tree):
    text = _pref_errors(tree, [pref("A"), pref("B", value_type="integer")])
    assert ("preferences[1].value_type: must be 'bool', 'int', 'string', or 'float', "
            "got 'integer'") in text


def test_min_version_unknown(tree):
    text = _pref_errors(tree, [pref("A", min_version="tiger")])
    assert "preferences[0].min_version: unknown version 'tiger'" in text


def test_max_version_unknown(tree):
    text = _pref_errors(tree, [pref("A"), pref("B"), pref("C", max_version="leopard")])
    assert "preferences[2].max_version: unknown version 'leopard'" in text


def test_min_later_than_max(tree):
    text = _pref_errors(tree, [pref("A", min_version="sonoma", max_version="mojave")])
    assert "preferences[0]: min_version 'sonoma' is later than max_version 'mojave'" in text


@pytest.mark.parametrize("field", ["name", "domain", "key", "value", "value_type",
                                   "apply_command"])
def test_required_pref_fields(tree, field):
    p = pref("A")
    del p[field]
    text = _pref_errors(tree, [p])
    assert field in text


def test_invalid_preferences_fail_plan(tree):
    write_prefs(tree, "sys/p.json", [pref("A", value_type="nope")])
    r = plan(tree)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == validate(tree).out_json()


def test_unrecognized_schema_message(tree):
    tree.write("a/c.json", {"version": "1", "schema": "widgets"})
    r = validate(tree)
    assert r.code == 1
    text = errors_text(file_entry(r.out_json(), "a/c.json"))
    assert "schema: unrecognized schema 'widgets'" in text


@pytest.mark.parametrize("schema", ["module", "preferences", "dock"])
def test_recognized_schemas_no_unrecognized_error(tree, schema):
    if schema == "module":
        tree.mod("a/c.json")
    elif schema == "preferences":
        write_prefs(tree, "a/c.json", [pref("A")])
    else:
        write_dock(tree, "a/c.json", ["Safari"])
    r = validate(tree)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


# ---------------------------------------------------------------------------
# Validation: dock
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("osval", [None, "linux", "macOS"])
def test_dock_os_required_macos(tree, osval):
    write_dock(tree, "d/dock.json", ["Safari"], os=osval)
    r = validate(tree)
    assert r.code == 1
    text = errors_text(file_entry(r.out_json(), "d/dock.json"))
    assert "dock: 'os' is required and must be 'macos'" in text


@pytest.mark.parametrize("items", [None, [], "Safari", ["Safari", 3], [{"a": 1}]])
def test_dock_items_invalid(tree, items):
    data = {"version": "1", "schema": "dock", "os": "macos"}
    if items is not None:
        data["items"] = items
    tree.write("d/dock.json", data)
    r = validate(tree)
    assert r.code == 1
    e = file_entry(r.out_json(), "d/dock.json")
    assert e["valid"] is False
    assert "items" in errors_text(e)


def test_multiple_dock_configs_invalid(tree):
    write_dock(tree, "a/dock.json", ["Safari"])
    write_dock(tree, "b/c/dock.yaml".replace(".yaml", ".json"), ["Firefox"])
    r = validate(tree)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    msg = "multiple 'dock' schemas found — only one is allowed"
    for path in ("a/dock.json", "b/c/dock.json"):
        e = file_entry(out, path)
        assert e["valid"] is False
        assert msg in errors_text(e)


def test_multiple_dock_configs_fail_plan_even_with_linux_filter(tree):
    write_dock(tree, "a/dock.json", ["Safari"])
    write_dock(tree, "b/dock.json", ["Firefox"])
    tree.mod("lin/c.json", os={"name": "linux"})
    r = plan(tree, "--os", "linux")
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == validate(tree).out_json()


def test_multiple_dock_configs_fail_plan_with_module_filter(tree):
    write_dock(tree, "a/dock.json", ["Safari"])
    write_dock(tree, "b/dock.json", ["Firefox"])
    tree.mod("other/c.json")
    r = plan(tree, "--module", "other")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_invalid_pref_in_filtered_module_still_fails_plan(tree):
    write_prefs(tree, "sys/p.json", [pref("A", max_version="bogus")])
    tree.mod("other/c.json")
    r = plan(tree, "--module", "other")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


# ---------------------------------------------------------------------------
# Conflict detection
# ---------------------------------------------------------------------------

def test_conflict_across_modules(tree):
    tree.write("git/gitconfig", "x")
    tree.write("tools/gitconfig", "x")
    tree.mod("git/c.json", actions=[
        {"type": "link", "source": "gitconfig", "destination": "~/.gitconfig"}])
    tree.mod("tools/c.json", actions=[
        {"type": "copy", "source": "gitconfig", "destination": f"{FAKE_HOME}/.gitconfig"}])
    r = plan(tree)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "conflict"
    assert err["conflicts"] == [{
        "destination": f"{FAKE_HOME}/.gitconfig",
        "sources": [
            {"module": "git", "type": "link", "source": tree.abs("git/gitconfig")},
            {"module": "tools", "type": "copy", "source": tree.abs("tools/gitconfig")},
        ],
    }]


def test_conflict_within_module(tree):
    tree.write("m/b", "x")
    tree.write("m/a", "x")
    tree.mod("m/c.json", actions=[
        {"type": "link", "source": "b", "destination": "/opt/x"},
        {"type": "copy", "source": "a", "destination": "/opt/x"},
    ])
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert err["conflicts"] == [{
        "destination": "/opt/x",
        "sources": [
            {"module": "m", "type": "copy", "source": tree.abs("m/a")},
            {"module": "m", "type": "link", "source": tree.abs("m/b")},
        ],
    }]


def test_conflict_same_source_sorted_by_type(tree):
    tree.write("m/a", "x")
    tree.mod("m/c.json", actions=[
        {"type": "link", "source": "a", "destination": "/opt/x"},
        {"type": "copy", "source": "a", "destination": "/opt/x"},
    ])
    r = plan(tree)
    assert r.code == 1
    srcs = r.err_json()["conflicts"][0]["sources"]
    assert [s["type"] for s in srcs] == ["copy", "link"]


def test_conflicts_sorted_by_destination_and_module(tree):
    for mod in ("zeta", "alpha", "mid"):
        tree.write(f"{mod}/f", "x")
    tree.mod("zeta/c.json", actions=[
        {"type": "copy", "source": "f", "destination": "/opt/b"},
        {"type": "link", "source": "f", "destination": "/opt/a"},
    ])
    tree.mod("alpha/c.json", actions=[
        {"type": "link", "source": "f", "destination": "/opt/b"},
    ])
    tree.mod("mid/c.json", actions=[
        {"type": "copy", "source": "f", "destination": "/opt/a"},
        {"type": "copy", "source": "f", "destination": "/opt/unique"},
    ])
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert err["conflicts"] == [
        {"destination": "/opt/a", "sources": [
            {"module": "mid", "type": "copy", "source": tree.abs("mid/f")},
            {"module": "zeta", "type": "link", "source": tree.abs("zeta/f")},
        ]},
        {"destination": "/opt/b", "sources": [
            {"module": "alpha", "type": "link", "source": tree.abs("alpha/f")},
            {"module": "zeta", "type": "copy", "source": tree.abs("zeta/f")},
        ]},
    ]


def test_conflict_three_sources(tree):
    for mod in ("c", "a", "b"):
        tree.write(f"{mod}/f", "x")
        tree.mod(f"{mod}/c.json", actions=[
            {"type": "link", "source": "f", "destination": "~/.f"}])
    r = plan(tree)
    assert r.code == 1
    conflicts = r.err_json()["conflicts"]
    assert len(conflicts) == 1
    assert [s["module"] for s in conflicts[0]["sources"]] == ["a", "b", "c"]


def test_conflict_after_path_resolution(tree):
    # "hidden" and "~" expansion and normalization produce the same absolute path
    tree.write("a/zshrc", "x")
    tree.write("b/zshrc", "x")
    tree.mod("a/c.json", actions=[
        {"type": "link", "source": "zshrc", "destination": "~/zshrc", "hidden": True}])
    tree.mod("b/c.json", actions=[
        {"type": "copy", "source": "zshrc", "destination": f"{FAKE_HOME}/sub/../.zshrc"}])
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert err["conflicts"][0]["destination"] == f"{FAKE_HOME}/.zshrc"


def test_conflict_via_wildcard(tree):
    tree.write("a/vimrc", "x")
    tree.write("b/vimrc", "x")
    tree.mod("a/c.json", actions=[{"type": "link", "source": "*", "destination": "/opt/cfg/"}])
    tree.mod("b/c.json", actions=[{"type": "copy", "source": "vimrc",
                                   "destination": "/opt/cfg/vimrc"}])
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["conflicts"] == [{"destination": "/opt/cfg/vimrc", "sources": [
        {"module": "a", "type": "link", "source": tree.abs("a/vimrc")},
        {"module": "b", "type": "copy", "source": tree.abs("b/vimrc")},
    ]}]


def test_run_actions_do_not_conflict(tree):
    tree.write("a/s.sh", "x")
    tree.write("b/s.sh", "x")
    tree.mod("a/c.json", actions=[{"type": "run", "source": "s.sh", "destination": "/opt/x"}])
    tree.mod("b/c.json", actions=[
        {"type": "run", "source": "s.sh"},
        {"type": "copy", "source": "s.sh", "destination": "/opt/x"},
    ])
    r = plan(tree)
    assert r.code == 0, r.stderr


def test_same_package_and_preferences_do_not_conflict(tree):
    tree.mod("a/c.json", os={"name": "macos", "package_manager": "brew", "packages": ["git"]})
    tree.mod("b/c.json", os={"name": "macos", "package_manager": "brew", "packages": ["git"]})
    write_prefs(tree, "a/p.json", [pref("Same")])
    write_prefs(tree, "b/p.json", [pref("Same")])
    r = plan(tree)
    assert r.code == 0, r.stderr
    assert len(r.out_json()["modules"]) == 2


def test_conflict_avoided_by_os_filter(tree):
    tree.write("a/f", "x")
    tree.write("b/f", "x")
    tree.mod("a/c.json", os={"name": "macos"},
             actions=[{"type": "link", "source": "f", "destination": "/opt/f"}])
    tree.mod("b/c.json", os={"name": "linux"},
             actions=[{"type": "link", "source": "f", "destination": "/opt/f"}])
    assert plan(tree).code == 1
    assert plan(tree).err_json()["error"] == "conflict"
    p = ok_plan(tree, "--os", "linux")
    assert [m["name"] for m in p["modules"]] == ["b"]


def test_conflict_avoided_by_module_filter(tree):
    tree.write("a/f", "x")
    tree.write("b/f", "x")
    tree.mod("a/c.json", actions=[{"type": "link", "source": "f", "destination": "/opt/f"}])
    tree.mod("b/c.json", actions=[{"type": "copy", "source": "f", "destination": "/opt/f"}])
    p = ok_plan(tree, "--module", "a")
    assert [m["name"] for m in p["modules"]] == ["a"]
    r = plan(tree, "--module", "a", "b")
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"


def test_validation_error_takes_precedence_over_conflict(tree):
    tree.write("a/f", "x")
    tree.write("b/f", "x")
    tree.mod("a/c.json", actions=[{"type": "link", "source": "f", "destination": "/opt/f"}])
    tree.mod("b/c.json", actions=[{"type": "copy", "source": "f", "destination": "/opt/f"}])
    write_prefs(tree, "c/p.json", [pref("A", value_type="bad")])
    r = plan(tree)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_distinct_destinations_no_conflict(tree):
    tree.write("a/f", "x")
    tree.write("b/f", "x")
    tree.mod("a/c.json", actions=[{"type": "link", "source": "f", "destination": "/opt/f1"}])
    tree.mod("b/c.json", actions=[{"type": "link", "source": "f", "destination": "/opt/f2"}])
    assert plan(tree).code == 0
