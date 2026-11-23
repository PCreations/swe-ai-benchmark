"""Acceptance tests: preferences schema, dock schema, --os-version, conflicts."""
import json

import pytest

from conftest import write


def mod(**kw):
    d = {"version": "1", "schema": "module"}
    d.update(kw)
    return d


def prefs(*entries):
    return {"version": "1", "schema": "preferences", "preferences": list(entries)}


def dock(items=None, **kw):
    d = {"version": "1", "schema": "dock", "os": "macos",
         "items": items if items is not None else ["Safari", "Firefox"]}
    d.update(kw)
    return d


def pref(name="P", **kw):
    d = {
        "name": name,
        "domain": "com.apple.dock",
        "key": "k-" + name,
        "value": True,
        "value_type": "bool",
        "apply_command": f"defaults write com.apple.dock k-{name} -bool true",
    }
    d.update(kw)
    return d


def pref_action(p):
    a = {
        "type": "set_preference",
        "name": p["name"],
        "domain": p["domain"],
        "key": p["key"],
        "value": p["value"],
        "value_type": p["value_type"],
        "apply_command": p["apply_command"],
    }
    if "check_command" in p:
        a["check_command"] = p["check_command"]
        if "expected_state" in p:
            a["expected_state"] = p["expected_state"]
    return a


def file_entry(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f
    raise AssertionError(f"{path} not in {payload['files']}")


def validate_errors(rig, cfgdir, rel, cfg):
    write(cfgdir, rel, cfg)
    r = rig("validate", cfgdir)
    assert r.code == 1, r.stdout
    p = r.out_json()
    assert p["valid"] is False
    e = file_entry(p, rel)
    assert e["valid"] is False
    return e["errors"]


def plan_ok(rig, *args):
    r = rig("plan", *args)
    assert r.code == 0, r.stderr
    return r.out_json()


def module_actions(plan, name):
    for m in plan["modules"]:
        if m["name"] == name:
            return m["actions"]
    raise AssertionError(f"{name} not in {plan}")


# ------------------------------------------------------------ spec example


def test_spec_example_os_version_and_enabled(rig, cfgdir):
    write(cfgdir, "system/module.yaml", """version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - dockutil
""")
    write(cfgdir, "system/preferences.yaml", """version: "1"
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
""")
    plan = plan_ok(rig, cfgdir, "--os", "macos", "--os-version", "catalina")
    assert plan == {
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


def test_validate_accepts_preferences_and_dock(rig, cfgdir):
    write(cfgdir, "system/module.yaml", mod())
    write(cfgdir, "system/preferences.yaml", prefs(pref("a", check_command="c", expected_state="1",
                                                       min_version="mojave", max_version="ventura",
                                                       enabled=True)))
    write(cfgdir, "system/dock.yaml", dock())
    r = rig("validate", cfgdir)
    assert r.code == 0, r.stdout
    assert r.out_json() == {
        "valid": True,
        "files": [
            {"path": "system/dock.yaml", "valid": True},
            {"path": "system/module.yaml", "valid": True},
            {"path": "system/preferences.yaml", "valid": True},
        ],
    }


# ------------------------------------------------------------ set_preference


def test_full_preference_action_shape(rig, cfgdir):
    p = pref("Disable dock auto-rearranging", key="mru-spaces", value=False,
             check_command="defaults read com.apple.dock mru-spaces", expected_state="0",
             apply_command="defaults write com.apple.dock mru-spaces -bool false",
             min_version="mojave", max_version="ventura", enabled=True)
    write(cfgdir, "sys/p.yaml", prefs(p))
    plan = plan_ok(rig, cfgdir)
    assert plan == {"modules": [{"name": "sys", "actions": [{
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


def test_preferences_only_directory_is_module(rig, cfgdir):
    p = pref("x")
    write(cfgdir, "prefs/p.json", prefs(p))
    assert plan_ok(rig, cfgdir) == {"modules": [{"name": "prefs", "actions": [pref_action(p)]}]}


def test_check_command_without_expected_state(rig, cfgdir):
    p = pref("x", check_command="defaults read com.apple.dock k-x")
    write(cfgdir, "s/p.json", prefs(p))
    a = module_actions(plan_ok(rig, cfgdir), "s")
    assert a == [pref_action(p)]
    assert "check_command" in a[0] and "expected_state" not in a[0]


def test_no_check_command_omits_both(rig, cfgdir):
    p = pref("x")
    write(cfgdir, "s/p.json", prefs(p))
    a = module_actions(plan_ok(rig, cfgdir), "s")[0]
    assert "check_command" not in a and "expected_state" not in a
    assert "min_version" not in a and "max_version" not in a and "enabled" not in a


def test_value_types_preserved(rig, cfgdir):
    entries = [
        pref("b", value=False, value_type="bool"),
        pref("i", value=42, value_type="int"),
        pref("s", value="YES", value_type="string"),
        pref("f", value=1.5, value_type="float"),
    ]
    write(cfgdir, "s/p.json", prefs(*entries))
    a = module_actions(plan_ok(rig, cfgdir), "s")
    assert a == [pref_action(p) for p in entries]
    assert a[0]["value"] is False
    assert a[1]["value"] == 42 and isinstance(a[1]["value"], int)
    assert a[2]["value"] == "YES"
    assert a[3]["value"] == 1.5


def test_value_preserved_from_yaml(rig, cfgdir):
    write(cfgdir, "s/p.yaml", """version: "1"
schema: preferences
preferences:
  - name: n
    domain: d
    key: k
    value: 0
    value_type: int
    apply_command: cmd
  - name: m
    domain: d
    key: k2
    value: "0"
    value_type: string
    apply_command: cmd2
""")
    a = module_actions(plan_ok(rig, cfgdir), "s")
    assert a[0]["value"] == 0 and isinstance(a[0]["value"], int)
    assert a[1]["value"] == "0"


def test_enabled_false_omitted_and_order_preserved(rig, cfgdir):
    entries = [pref("zeta"), pref("alpha", enabled=False), pref("mid"), pref("beta", enabled=True)]
    write(cfgdir, "s/p.json", prefs(*entries))
    a = module_actions(plan_ok(rig, cfgdir), "s")
    assert [x["name"] for x in a] == ["zeta", "mid", "beta"]


def test_all_disabled_module_still_present(rig, cfgdir):
    write(cfgdir, "s/p.json", prefs(pref("a", enabled=False)))
    assert plan_ok(rig, cfgdir) == {"modules": [{"name": "s", "actions": []}]}


# ------------------------------------------------------------ --os-version


def _version_tree(cfgdir):
    write(cfgdir, "s/p.json", prefs(
        pref("range", min_version="mojave", max_version="ventura"),
        pref("from_catalina", min_version="catalina"),
        pref("until_sierra", max_version="sierra"),
        pref("any"),
    ))


@pytest.mark.parametrize("version,expected", [
    ("yosemite", ["until_sierra", "any"]),
    ("sierra", ["until_sierra", "any"]),
    ("high_sierra", ["any"]),
    ("mojave", ["range", "any"]),
    ("catalina", ["range", "from_catalina", "any"]),
    ("ventura", ["range", "from_catalina", "any"]),
    ("sonoma", ["from_catalina", "any"]),
])
def test_os_version_filter_inclusive(rig, cfgdir, version, expected):
    _version_tree(cfgdir)
    a = module_actions(plan_ok(rig, cfgdir, "--os-version", version), "s")
    assert [x["name"] for x in a] == expected


def test_no_os_version_includes_all_enabled(rig, cfgdir):
    _version_tree(cfgdir)
    a = module_actions(plan_ok(rig, cfgdir), "s")
    assert [x["name"] for x in a] == ["range", "from_catalina", "until_sierra", "any"]


def test_os_version_filters_all_module_kept(rig, cfgdir):
    write(cfgdir, "s/p.json", prefs(pref("a", min_version="sonoma")))
    write(cfgdir, "t/c.json", mod())
    plan = plan_ok(rig, cfgdir, "--os-version", "mojave")
    assert plan == {"modules": [{"name": "s", "actions": []}, {"name": "t", "actions": []}]}


def test_os_version_does_not_affect_other_actions(rig, cfgdir):
    write(cfgdir, "s/c.json", mod(os={"name": "macos", "package_manager": "brew", "packages": ["git"]}))
    write(cfgdir, "s/p.json", prefs(pref("a", max_version="yosemite")))
    plan = plan_ok(rig, cfgdir, "--os-version", "sonoma")
    assert plan == {"modules": [{"name": "s", "actions": [
        {"type": "install_package", "manager": "brew", "package": "git"}]}]}


def test_unknown_os_version(rig, cfgdir):
    write(cfgdir, "s/p.json", prefs(pref("a")))
    r = rig("plan", cfgdir, "--os-version", "tiger")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "unknown_os_version", "details": "unknown version 'tiger'"}


# ------------------------------------------------------------ dock


def test_dock_action_shape_and_order(rig, cfgdir):
    items = ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"]
    write(cfgdir, "desk/dock.yaml", """version: "1"
schema: "dock"

os: macos

items:
  - Launchpad
  - Safari
  - Firefox
  - iTerm
  - System Preferences
""")
    assert plan_ok(rig, cfgdir) == {"modules": [{"name": "desk", "actions": [
        {"type": "configure_dock", "items": items}]}]}


def test_dock_os_filter(rig, cfgdir):
    write(cfgdir, "desk/dock.json", dock(["Safari"]))
    write(cfgdir, "other/c.json", mod())
    mac = plan_ok(rig, cfgdir, "--os", "macos")
    assert module_actions(mac, "desk") == [{"type": "configure_dock", "items": ["Safari"]}]
    lin = plan_ok(rig, cfgdir, "--os", "linux")
    assert lin == {"modules": [{"name": "other", "actions": []}]}


def test_dock_module_filter(rig, cfgdir):
    write(cfgdir, "desk/dock.json", dock(["Safari"]))
    write(cfgdir, "other/c.json", mod())
    assert [m["name"] for m in plan_ok(rig, cfgdir, "--module", "other")["modules"]] == ["other"]
    assert [m["name"] for m in plan_ok(rig, cfgdir, "--module", "desk")["modules"]] == ["desk"]


def test_dock_not_affected_by_os_version(rig, cfgdir):
    write(cfgdir, "desk/dock.json", dock(["Safari"]))
    plan = plan_ok(rig, cfgdir, "--os-version", "yosemite")
    assert plan == {"modules": [{"name": "desk", "actions": [
        {"type": "configure_dock", "items": ["Safari"]}]}]}


# ------------------------------------------------------------ ordering


def test_full_action_ordering(rig, cfgdir, home):
    write(cfgdir, "sys/gitconfig", "")
    write(cfgdir, "sys/setup.sh", "")
    write(cfgdir, "sys/module.json", mod(
        os={"name": "macos", "package_manager": "brew", "packages": ["dockutil", "coreutils"],
            "applications": ["slack"]},
        actions=[
            {"type": "run", "source": "setup.sh"},
            {"type": "link", "source": "gitconfig", "destination": "~/.gitconfig"},
        ],
    ))
    p1, p2 = pref("second"), pref("first")
    write(cfgdir, "sys/preferences.json", prefs(p1, p2))
    write(cfgdir, "sys/dock.json", dock(["Safari"]))
    plan = plan_ok(rig, cfgdir, "--os", "macos")
    assert plan == {"modules": [{"name": "sys", "actions": [
        {"type": "install_package", "manager": "brew", "package": "coreutils"},
        {"type": "install_package", "manager": "brew", "package": "dockutil"},
        {"type": "install_application", "manager": "brew", "application": "slack"},
        {"type": "run", "source": f"{cfgdir}/sys/setup.sh", "elevated": False},
        {"type": "link", "source": f"{cfgdir}/sys/gitconfig",
         "destination": f"{home}/.gitconfig", "elevated": False},
        pref_action(p1),
        pref_action(p2),
        {"type": "configure_dock", "items": ["Safari"]},
    ]}]}


# ------------------------------------------------------------ validation


def test_unrecognized_schema_message(rig, cfgdir):
    errs = validate_errors(rig, cfgdir, "m/c.json", mod(schema="other"))
    assert "schema: unrecognized schema 'other'" in errs


@pytest.mark.parametrize("bad", ["boolean", "integer", "str", "double"])
def test_pref_bad_value_type(rig, cfgdir, bad):
    errs = validate_errors(rig, cfgdir, "m/p.json",
                           prefs(pref("a"), pref("b", value_type=bad)))
    assert ("preferences[1].value_type: must be 'bool', 'int', 'string', or 'float', "
            f"got '{bad}'") in errs


def test_pref_unknown_min_version(rig, cfgdir):
    errs = validate_errors(rig, cfgdir, "m/p.json", prefs(pref("a", min_version="tiger")))
    assert "preferences[0].min_version: unknown version 'tiger'" in errs


def test_pref_unknown_max_version(rig, cfgdir):
    errs = validate_errors(rig, cfgdir, "m/p.json",
                           prefs(pref("a"), pref("b"), pref("c", max_version="sequoia")))
    assert "preferences[2].max_version: unknown version 'sequoia'" in errs


def test_pref_min_later_than_max(rig, cfgdir):
    errs = validate_errors(rig, cfgdir, "m/p.json",
                           prefs(pref("a", min_version="ventura", max_version="mojave")))
    assert "preferences[0]: min_version 'ventura' is later than max_version 'mojave'" in errs


def test_pref_min_equals_max_valid(rig, cfgdir):
    write(cfgdir, "m/p.json", prefs(pref("a", min_version="sonoma", max_version="sonoma")))
    r = rig("validate", cfgdir)
    assert r.code == 0, r.stdout


@pytest.mark.parametrize("field", ["name", "domain", "key", "value", "value_type", "apply_command"])
def test_pref_required_fields(rig, cfgdir, field):
    p = pref("a")
    del p[field]
    errs = validate_errors(rig, cfgdir, "m/p.json", prefs(p))
    assert any(field in e for e in errs), errs


def test_preferences_key_missing_invalid(rig, cfgdir):
    validate_errors(rig, cfgdir, "m/p.json", {"version": "1", "schema": "preferences"})


@pytest.mark.parametrize("cfg", [
    {"version": "1", "schema": "dock", "items": ["Safari"]},
    {"version": "1", "schema": "dock", "os": "linux", "items": ["Safari"]},
])
def test_dock_os_required_macos(rig, cfgdir, cfg):
    errs = validate_errors(rig, cfgdir, "d/dock.json", cfg)
    assert "dock: 'os' is required and must be 'macos'" in errs


@pytest.mark.parametrize("items", [None, [], "Safari", ["Safari", 3]])
def test_dock_items_invalid(rig, cfgdir, items):
    cfg = {"version": "1", "schema": "dock", "os": "macos"}
    if items is not None:
        cfg["items"] = items
    errs = validate_errors(rig, cfgdir, "d/dock.json", cfg)
    assert any("items" in e for e in errs), errs


def test_multiple_dock_configs(rig, cfgdir):
    write(cfgdir, "a/dock.json", dock())
    write(cfgdir, "b/dock.json", dock())
    write(cfgdir, "c/c.json", mod())
    r = rig("validate", cfgdir)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    msg = "multiple 'dock' schemas found — only one is allowed"
    for path in ("a/dock.json", "b/dock.json"):
        e = file_entry(p, path)
        assert e["valid"] is False
        assert msg in e["errors"]
    assert file_entry(p, "c/c.json") == {"path": "c/c.json", "valid": True}


@pytest.mark.parametrize("flags", [[], ["--os", "linux"], ["--module", "c"]])
def test_plan_multiple_dock_fails_regardless_of_filters(rig, cfgdir, flags):
    write(cfgdir, "a/dock.json", dock())
    write(cfgdir, "b/dock.json", dock())
    write(cfgdir, "c/c.json", mod(os={"name": "linux"}))
    r = rig("plan", cfgdir, *flags)
    assert r.code == 1
    assert r.stdout.strip() == ""
    e = r.err_json()
    assert e["error"] == "validation_failed"
    assert "only one is allowed" in json.dumps(e["details"], ensure_ascii=False)


def test_plan_invalid_pref_fails_even_if_filtered(rig, cfgdir):
    write(cfgdir, "a/p.json", prefs(pref("a", value_type="nope")))
    write(cfgdir, "b/c.json", mod())
    r = rig("plan", cfgdir, "--module", "b")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


# ------------------------------------------------------------ conflicts


def test_conflict_across_modules(rig, cfgdir, home):
    write(cfgdir, "git/gitconfig", "")
    write(cfgdir, "tools/gitconfig", "")
    write(cfgdir, "git/c.json", mod(actions=[
        {"type": "link", "source": "gitconfig", "destination": "~/.gitconfig"}]))
    write(cfgdir, "tools/c.json", mod(actions=[
        {"type": "copy", "source": "gitconfig", "destination": f"{home}/.gitconfig"}]))
    r = rig("plan", cfgdir)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "conflict", "conflicts": [{
        "destination": f"{home}/.gitconfig",
        "sources": [
            {"module": "git", "type": "link", "source": f"{cfgdir}/git/gitconfig"},
            {"module": "tools", "type": "copy", "source": f"{cfgdir}/tools/gitconfig"},
        ],
    }]}


def test_conflict_hidden_and_sorting(rig, cfgdir, home):
    for f in ("zz/b", "zz/a", "aa/x", "mm/q", "mm/r"):
        write(cfgdir, f, "")
    # zz: two sources to ~/.zshrc (via hidden) -> within module conflict
    write(cfgdir, "zz/c.json", mod(actions=[
        {"type": "link", "source": "b", "destination": "~/zshrc", "hidden": True},
        {"type": "copy", "source": "a", "destination": "~/.zshrc"},
    ]))
    write(cfgdir, "aa/c.json", mod(actions=[
        {"type": "link", "source": "x", "destination": "~/.zshrc"},
        {"type": "copy", "source": "x", "destination": "/etc/hosts"},
    ]))
    write(cfgdir, "mm/c.json", mod(actions=[
        {"type": "link", "source": "q", "destination": "/etc/hosts"},
        {"type": "copy", "source": "r", "destination": "/opt/unique"},
    ]))
    r = rig("plan", cfgdir)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "conflict", "conflicts": [
        {"destination": "/etc/hosts", "sources": [
            {"module": "aa", "type": "copy", "source": f"{cfgdir}/aa/x"},
            {"module": "mm", "type": "link", "source": f"{cfgdir}/mm/q"},
        ]},
        {"destination": f"{home}/.zshrc", "sources": [
            {"module": "aa", "type": "link", "source": f"{cfgdir}/aa/x"},
            {"module": "zz", "type": "copy", "source": f"{cfgdir}/zz/a"},
            {"module": "zz", "type": "link", "source": f"{cfgdir}/zz/b"},
        ]},
    ]}


def test_conflict_same_source_sorted_by_type(rig, cfgdir):
    write(cfgdir, "m/f", "")
    write(cfgdir, "m/c.json", mod(actions=[
        {"type": "link", "source": "f", "destination": "/opt/f"},
        {"type": "copy", "source": "f", "destination": "/opt/f"},
    ]))
    r = rig("plan", cfgdir)
    assert r.code == 1
    assert r.err_json() == {"error": "conflict", "conflicts": [
        {"destination": "/opt/f", "sources": [
            {"module": "m", "type": "copy", "source": f"{cfgdir}/m/f"},
            {"module": "m", "type": "link", "source": f"{cfgdir}/m/f"},
        ]},
    ]}


def test_conflict_via_wildcard(rig, cfgdir, home):
    write(cfgdir, "a/vimrc", "")
    write(cfgdir, "a/c.json", mod(actions=[
        {"type": "link", "source": "*", "destination": "~/", "hidden": True}]))
    write(cfgdir, "b/vimrc", "")
    write(cfgdir, "b/c.json", mod(actions=[
        {"type": "copy", "source": "vimrc", "destination": "~/.vimrc"}]))
    r = rig("plan", cfgdir)
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "conflict"
    assert [c["destination"] for c in e["conflicts"]] == [f"{home}/.vimrc"]


def test_run_actions_do_not_conflict(rig, cfgdir):
    write(cfgdir, "a/s.sh", "")
    write(cfgdir, "b/s.sh", "")
    write(cfgdir, "a/c.json", mod(actions=[
        {"type": "run", "source": "s.sh", "destination": "/opt/x"}]))
    write(cfgdir, "b/c.json", mod(actions=[
        {"type": "run", "source": "s.sh", "destination": "/opt/x"},
        {"type": "run", "source": "s.sh"}]))
    plan = plan_ok(rig, cfgdir)
    assert [m["name"] for m in plan["modules"]] == ["a", "b"]


def test_non_file_actions_do_not_conflict(rig, cfgdir):
    write(cfgdir, "a/c.json", mod(os={"name": "macos", "package_manager": "brew",
                                      "packages": ["git"], "applications": ["slack"]}))
    write(cfgdir, "b/c.json", mod(os={"name": "macos", "package_manager": "brew",
                                      "packages": ["git"], "applications": ["slack"]}))
    p = pref("same")
    write(cfgdir, "a/p.json", prefs(p))
    write(cfgdir, "b/p.json", prefs(p, p))
    plan = plan_ok(rig, cfgdir)
    assert len(module_actions(plan, "b")) == 4


def test_conflict_avoided_by_os_filter(rig, cfgdir):
    write(cfgdir, "a/f", "")
    write(cfgdir, "b/f", "")
    write(cfgdir, "a/c.json", mod(os={"name": "macos"}, actions=[
        {"type": "link", "source": "f", "destination": "/opt/f"}]))
    write(cfgdir, "b/c.json", mod(os={"name": "linux"}, actions=[
        {"type": "copy", "source": "f", "destination": "/opt/f"}]))
    assert rig("plan", cfgdir).code == 1
    plan = plan_ok(rig, cfgdir, "--os", "linux")
    assert [m["name"] for m in plan["modules"]] == ["b"]


def test_conflict_avoided_by_module_filter(rig, cfgdir):
    write(cfgdir, "a/f", "")
    write(cfgdir, "b/f", "")
    write(cfgdir, "a/c.json", mod(actions=[
        {"type": "link", "source": "f", "destination": "/opt/f"}]))
    write(cfgdir, "b/c.json", mod(actions=[
        {"type": "copy", "source": "f", "destination": "/opt/f"}]))
    assert rig("plan", cfgdir, "--module", "a", "b").code == 1
    plan = plan_ok(rig, cfgdir, "--module", "a")
    assert [m["name"] for m in plan["modules"]] == ["a"]


def test_conflict_normalized_paths(rig, cfgdir):
    write(cfgdir, "a/f", "")
    write(cfgdir, "b/f", "")
    write(cfgdir, "a/c.json", mod(actions=[
        {"type": "link", "source": "f", "destination": "/opt/x/../f"}]))
    write(cfgdir, "b/c.json", mod(actions=[
        {"type": "copy", "source": "f", "destination": "/opt//f"}]))
    r = rig("plan", cfgdir)
    assert r.code == 1
    assert [c["destination"] for c in r.err_json()["conflicts"]] == ["/opt/f"]


def test_validation_precedes_conflict(rig, cfgdir):
    write(cfgdir, "a/f", "")
    write(cfgdir, "b/f", "")
    write(cfgdir, "a/c.json", mod(actions=[
        {"type": "link", "source": "f", "destination": "/opt/f"}]))
    write(cfgdir, "b/c.json", mod(actions=[
        {"type": "copy", "source": "f", "destination": "/opt/f"}]))
    write(cfgdir, "z/c.json", mod(os={"name": "windows"}))
    r = rig("plan", cfgdir)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"
