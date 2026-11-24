"""Acceptance tests: preferences schema, dock schema, os-version filter, conflicts."""
import json

from conftest import write

MOD = 'version: "1"\nschema: "module"\n'
PREFS = 'version: "1"\nschema: "preferences"\n'
DOCK = 'version: "1"\nschema: "dock"\n'

PREF_FULL = (
    "  - name: \"Disable dock auto-rearranging\"\n"
    "    domain: com.apple.dock\n"
    "    key: mru-spaces\n"
    "    value: false\n"
    "    value_type: bool\n"
    "    check_command: \"defaults read com.apple.dock mru-spaces\"\n"
    "    expected_state: \"0\"\n"
    "    apply_command: \"defaults write com.apple.dock mru-spaces -bool false\"\n"
    "    min_version: mojave\n"
    "    max_version: ventura\n"
    "    enabled: true\n"
)

PREF_FULL_ACTION = {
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


def pref(name, extra="", value="1", value_type="int"):
    return (
        f"  - name: \"{name}\"\n"
        f"    domain: d.{name}\n"
        f"    key: k{name}\n"
        f"    value: {value}\n"
        f"    value_type: {value_type}\n"
        f"    apply_command: \"apply {name}\"\n"
        + extra
    )


def pref_action(name, value=1, value_type="int"):
    return {
        "type": "set_preference",
        "name": name,
        "domain": f"d.{name}",
        "key": f"k{name}",
        "value": value,
        "value_type": value_type,
        "apply_command": f"apply {name}",
    }


def ok_plan(r):
    assert r.code == 0, r.stderr
    return r.out_json()


def names(plan):
    return [m["name"] for m in plan["modules"]]


def validation_errors(rig, cfg, path):
    r = rig("validate", cfg)
    assert r.code == 1, r.stdout
    out = r.out_json()
    assert out["valid"] is False
    entry = next(f for f in out["files"] if f["path"] == path)
    assert entry["valid"] is False
    # recognised schemas must never be reported as unknown/unrecognized
    assert not any(e.startswith("schema:") for e in entry["errors"]), entry["errors"]
    return entry["errors"]


def write_prefs(cfg, rel, body):
    write(cfg, rel, PREFS + "preferences:\n" + body)


# ----------------------------------------------------------- spec example

def test_spec_example_module_with_preferences(rig, cfg):
    write(cfg, "system/module.yaml", MOD +
          "os:\n  name: macos\n  package_manager: brew\n  packages:\n    - dockutil\n")
    write_prefs(cfg, "system/preferences.yaml",
                "  - name: \"Disable auto-rearranging\"\n"
                "    domain: com.apple.dock\n"
                "    key: mru-spaces\n"
                "    value: false\n"
                "    value_type: bool\n"
                "    apply_command: \"defaults write com.apple.dock mru-spaces -bool false\"\n"
                "    min_version: mojave\n"
                "  - name: \"Show battery percentage\"\n"
                "    domain: com.apple.menuextra.battery\n"
                "    key: ShowPercent\n"
                "    value: \"YES\"\n"
                "    value_type: string\n"
                "    apply_command: \"defaults write com.apple.menuextra.battery ShowPercent -string YES\"\n"
                "    enabled: false\n")
    out = ok_plan(rig("plan", cfg, "--os", "macos", "--os-version", "catalina"))
    assert out == {"modules": [{"name": "system", "actions": [
        {"type": "install_package", "manager": "brew", "package": "dockutil"},
        {"type": "set_preference", "name": "Disable auto-rearranging",
         "domain": "com.apple.dock", "key": "mru-spaces", "value": False,
         "value_type": "bool",
         "apply_command": "defaults write com.apple.dock mru-spaces -bool false"},
    ]}]}


# ------------------------------------------------------------- preferences

def test_validate_accepts_preferences_and_dock(rig, cfg):
    write_prefs(cfg, "sys/preferences.yaml", PREF_FULL)
    write(cfg, "dock/dock.yaml", DOCK + "os: macos\nitems:\n  - Safari\n")
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    assert r.out_json() == {"valid": True, "files": [
        {"path": "dock/dock.yaml", "valid": True},
        {"path": "sys/preferences.yaml", "valid": True},
    ]}


def test_preferences_only_directory_is_module(rig, cfg):
    write_prefs(cfg, "sys/preferences.yaml", PREF_FULL)
    out = ok_plan(rig("plan", cfg))
    assert out == {"modules": [{"name": "sys", "actions": [PREF_FULL_ACTION]}]}


def test_preference_check_command_without_expected_state(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", pref("a", "    check_command: \"check a\"\n"))
    out = ok_plan(rig("plan", cfg))
    exp = pref_action("a")
    exp["check_command"] = "check a"
    assert out["modules"][0]["actions"] == [exp]


def test_preference_expected_state_without_check_command_omitted(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", pref("a", "    expected_state: \"1\"\n"))
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [pref_action("a")]


def test_preference_values_preserved(rig, cfg):
    write_prefs(cfg, "sys/p.yaml",
                pref("i", value="42", value_type="int")
                + pref("f", value="1.5", value_type="float")
                + pref("s", value="\"hello\"", value_type="string")
                + pref("b", value="true", value_type="bool"))
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [
        pref_action("i", 42, "int"),
        pref_action("f", 1.5, "float"),
        pref_action("s", "hello", "string"),
        pref_action("b", True, "bool"),
    ]


def test_preferences_json_config(rig, cfg):
    data = {"version": "1", "schema": "preferences", "preferences": [
        {"name": "z", "domain": "d", "key": "k", "value": 0, "value_type": "int",
         "apply_command": "c"}]}
    write(cfg, "sys/p.json", json.dumps(data))
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [
        {"type": "set_preference", "name": "z", "domain": "d", "key": "k", "value": 0,
         "value_type": "int", "apply_command": "c"}]


def test_preferences_config_order_and_disabled(rig, cfg):
    write_prefs(cfg, "sys/p.yaml",
                pref("zeta") + pref("alpha", "    enabled: false\n")
                + pref("mid", "    enabled: true\n") + pref("beta"))
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [
        pref_action("zeta"), pref_action("mid"), pref_action("beta")]


def test_all_preferences_disabled_module_still_listed(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", pref("a", "    enabled: false\n"))
    out = ok_plan(rig("plan", cfg))
    assert out == {"modules": [{"name": "sys", "actions": []}]}


def test_preferences_with_module_os_filter(rig, cfg):
    write(cfg, "sys/module.yaml", MOD + "os:\n  name: macos\n")
    write_prefs(cfg, "sys/p.yaml", pref("a"))
    out = ok_plan(rig("plan", cfg, "--os", "macos"))
    assert out == {"modules": [{"name": "sys", "actions": [pref_action("a")]}]}
    out = ok_plan(rig("plan", cfg, "--os", "linux"))
    assert out == {"modules": []}


def test_preferences_module_filter(rig, cfg):
    write_prefs(cfg, "a/p.yaml", pref("a"))
    write_prefs(cfg, "b/p.yaml", pref("b"))
    out = ok_plan(rig("plan", cfg, "--module", "b"))
    assert out == {"modules": [{"name": "b", "actions": [pref_action("b")]}]}


def test_modules_sorted_mixing_schemas(rig, cfg):
    write_prefs(cfg, "zz/p.yaml", pref("a"))
    write(cfg, "mm/config.yaml", MOD)
    write(cfg, "aa/dock.yaml", DOCK + "os: macos\nitems: [Safari]\n")
    out = ok_plan(rig("plan", cfg))
    assert names(out) == ["aa", "mm", "zz"]


# -------------------------------------------------------------- os-version

VERSIONS = ["yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
            "catalina", "big_sur", "monterey", "ventura", "sonoma"]


def _range_tree(cfg):
    write_prefs(cfg, "sys/p.yaml",
                pref("ranged", "    min_version: mojave\n    max_version: ventura\n")
                + pref("minonly", "    min_version: big_sur\n")
                + pref("maxonly", "    max_version: sierra\n")
                + pref("any")
                + pref("off", "    enabled: false\n"))


def _expected_for(version):
    idx = VERSIONS.index(version)
    out = []
    if VERSIONS.index("mojave") <= idx <= VERSIONS.index("ventura"):
        out.append("ranged")
    if idx >= VERSIONS.index("big_sur"):
        out.append("minonly")
    if idx <= VERSIONS.index("sierra"):
        out.append("maxonly")
    out.append("any")
    return out


def test_os_version_filter_all_versions(rig, cfg):
    _range_tree(cfg)
    for v in VERSIONS:
        out = ok_plan(rig("plan", cfg, "--os-version", v))
        got = [a["name"] for a in out["modules"][0]["actions"]]
        assert got == _expected_for(v), v


def test_os_version_spec_bounds(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", PREF_FULL)
    for v in ("mojave", "catalina", "ventura"):
        out = ok_plan(rig("plan", cfg, "--os-version", v))
        assert out["modules"][0]["actions"] == [PREF_FULL_ACTION], v
    for v in ("sierra", "sonoma"):
        out = ok_plan(rig("plan", cfg, "--os-version", v))
        assert out == {"modules": [{"name": "sys", "actions": []}]}, v


def test_no_os_version_includes_all_enabled(rig, cfg):
    _range_tree(cfg)
    out = ok_plan(rig("plan", cfg))
    assert [a["name"] for a in out["modules"][0]["actions"]] == [
        "ranged", "minonly", "maxonly", "any"]


def test_os_version_does_not_filter_other_actions(rig, cfg, home):
    write(cfg, "m/config.yaml", MOD + "os:\n  name: macos\n  package_manager: brew\n"
          "  packages: [git]\nactions:\n  - type: link\n    source: f\n    destination: ~/f\n")
    write(cfg, "m/f", "x")
    write(cfg, "other/config.yaml", MOD)
    out = ok_plan(rig("plan", cfg, "--os-version", "sonoma"))
    assert out == {"modules": [
        {"name": "m", "actions": [
            {"type": "install_package", "manager": "brew", "package": "git"},
            {"type": "link", "source": str(cfg / "m/f"), "destination": str(home / "f"),
             "elevated": False}]},
        {"name": "other", "actions": []},
    ]}


def test_unknown_os_version(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", pref("a"))
    r = rig("plan", cfg, "--os-version", "tahoe")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "unknown_os_version",
                            "details": "unknown version 'tahoe'"}


# --------------------------------------------------- preference validation

def test_pref_bad_value_type(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", pref("a") + pref("b", value_type="dict"))
    errs = validation_errors(rig, cfg, "sys/p.yaml")
    assert "preferences[1].value_type: must be 'bool', 'int', 'string', or 'float', got 'dict'" in errs


def test_pref_unknown_min_version(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", pref("a", "    min_version: tiger\n"))
    errs = validation_errors(rig, cfg, "sys/p.yaml")
    assert "preferences[0].min_version: unknown version 'tiger'" in errs


def test_pref_unknown_max_version(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", pref("a") + pref("b", "    max_version: leopard\n"))
    errs = validation_errors(rig, cfg, "sys/p.yaml")
    assert "preferences[1].max_version: unknown version 'leopard'" in errs


def test_pref_min_later_than_max(rig, cfg):
    write_prefs(cfg, "sys/p.yaml",
                pref("a", "    min_version: sonoma\n    max_version: mojave\n"))
    errs = validation_errors(rig, cfg, "sys/p.yaml")
    assert "preferences[0]: min_version 'sonoma' is later than max_version 'mojave'" in errs


def test_pref_min_equal_max_ok(rig, cfg):
    write_prefs(cfg, "sys/p.yaml",
                pref("a", "    min_version: catalina\n    max_version: catalina\n"))
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    out = ok_plan(rig("plan", cfg, "--os-version", "catalina"))
    assert out["modules"][0]["actions"] == [pref_action("a")]
    out = ok_plan(rig("plan", cfg, "--os-version", "big_sur"))
    assert out["modules"][0]["actions"] == []


def test_pref_missing_required_fields_invalid(rig, cfg):
    full = {"name": "a", "domain": "d", "key": "k", "value": 1, "value_type": "int",
            "apply_command": "c"}
    for field in full:
        entry = {k: v for k, v in full.items() if k != field}
        write(cfg, "sys/p.json", json.dumps(
            {"version": "1", "schema": "preferences", "preferences": [entry]}))
        errs = validation_errors(rig, cfg, "sys/p.json")
        assert errs, field


def test_invalid_preferences_blocks_plan(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", pref("a", value_type="list"))
    r = rig("plan", cfg)
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "validation_failed"
    assert e["details"]["valid"] is False
    errs = e["details"]["files"][0]["errors"]
    assert "preferences[0].value_type: must be 'bool', 'int', 'string', or 'float', got 'list'" in errs


def test_recognized_schemas_not_unknown(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", pref("a"))
    write(cfg, "d/dock.yaml", DOCK + "os: macos\nitems: [Safari]\n")
    write(cfg, "m/config.yaml", 'version: "1"\nschema: "bogus"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    files = {f["path"]: f for f in r.out_json()["files"]}
    assert files["sys/p.yaml"] == {"path": "sys/p.yaml", "valid": True}
    assert files["d/dock.yaml"] == {"path": "d/dock.yaml", "valid": True}
    assert files["m/config.yaml"]["valid"] is False
    assert any(e.startswith("schema:") and "bogus" in e
               for e in files["m/config.yaml"]["errors"])


# -------------------------------------------------------------------- dock

def test_dock_only_module(rig, cfg):
    write(cfg, "dock/dock.yaml", DOCK + "os: macos\nitems:\n  - Launchpad\n  - Safari\n"
          "  - Firefox\n  - iTerm\n  - System Preferences\n")
    out = ok_plan(rig("plan", cfg))
    assert out == {"modules": [{"name": "dock", "actions": [
        {"type": "configure_dock",
         "items": ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"]}]}]}


def test_dock_item_order_preserved(rig, cfg):
    write(cfg, "dock/dock.yaml", DOCK + "os: macos\nitems: [Zed, Firefox, Safari, Alpha]\n")
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [
        {"type": "configure_dock", "items": ["Zed", "Firefox", "Safari", "Alpha"]}]


def test_dock_os_filter(rig, cfg):
    write(cfg, "dock/dock.yaml", DOCK + "os: macos\nitems: [Safari]\n")
    write(cfg, "lin/config.yaml", MOD + "os:\n  name: linux\n")
    out = ok_plan(rig("plan", cfg, "--os", "macos"))
    assert out == {"modules": [
        {"name": "dock", "actions": [{"type": "configure_dock", "items": ["Safari"]}]}]}
    out = ok_plan(rig("plan", cfg, "--os", "linux"))
    assert out == {"modules": [{"name": "lin", "actions": []}]}


def test_dock_module_filter(rig, cfg):
    write(cfg, "dock/dock.yaml", DOCK + "os: macos\nitems: [Safari]\n")
    write(cfg, "other/config.yaml", MOD)
    out = ok_plan(rig("plan", cfg, "--module", "other"))
    assert names(out) == ["other"]


def test_dock_missing_os(rig, cfg):
    write(cfg, "dock/dock.yaml", DOCK + "items: [Safari]\n")
    errs = validation_errors(rig, cfg, "dock/dock.yaml")
    assert "dock: 'os' is required and must be 'macos'" in errs


def test_dock_wrong_os(rig, cfg):
    write(cfg, "dock/dock.yaml", DOCK + "os: linux\nitems: [Safari]\n")
    errs = validation_errors(rig, cfg, "dock/dock.yaml")
    assert "dock: 'os' is required and must be 'macos'" in errs


def test_dock_items_invalid(rig, cfg):
    for items in ("items: []\n", "", "items: Safari\n", "items: [Safari, 3]\n"):
        write(cfg, "dock/dock.yaml", DOCK + "os: macos\n" + items)
        errs = validation_errors(rig, cfg, "dock/dock.yaml")
        assert errs, items


def test_multiple_dock_configs(rig, cfg):
    write(cfg, "a/dock.yaml", DOCK + "os: macos\nitems: [Safari]\n")
    write(cfg, "b/dock.yaml", DOCK + "os: macos\nitems: [Firefox]\n")
    write(cfg, "c/config.yaml", MOD)
    r = rig("validate", cfg)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    files = {f["path"]: f for f in out["files"]}
    msg = "multiple 'dock' schemas found — only one is allowed"
    assert msg in files["a/dock.yaml"]["errors"]
    assert msg in files["b/dock.yaml"]["errors"]
    assert files["c/config.yaml"] == {"path": "c/config.yaml", "valid": True}


def test_multiple_dock_configs_plan_fails_even_when_filtered(rig, cfg):
    write(cfg, "a/dock.yaml", DOCK + "os: macos\nitems: [Safari]\n")
    write(cfg, "b/dock.yaml", DOCK + "os: macos\nitems: [Firefox]\n")
    write(cfg, "lin/config.yaml", MOD + "os:\n  name: linux\n")
    msg = "multiple 'dock' schemas found — only one is allowed"
    for args in (("--os", "linux"), ("--module", "lin")):
        r = rig("plan", cfg, *args)
        assert r.code == 1, args
        assert r.stdout.strip() == ""
        e = r.err_json()
        assert e["error"] == "validation_failed"
        files = {f["path"]: f for f in e["details"]["files"]}
        assert msg in files["a/dock.yaml"]["errors"]
        assert msg in files["b/dock.yaml"]["errors"]


def test_single_dock_excluded_by_os_filter_plans_fine(rig, cfg):
    write(cfg, "a/dock.yaml", DOCK + "os: macos\nitems: [Safari]\n")
    write(cfg, "lin/config.yaml", MOD + "os:\n  name: linux\n")
    out = ok_plan(rig("plan", cfg, "--os", "linux"))
    assert out == {"modules": [{"name": "lin", "actions": []}]}


def test_invalid_config_excluded_by_filter_still_fails(rig, cfg):
    write_prefs(cfg, "sys/p.yaml", pref("a", "    min_version: nope\n"))
    write(cfg, "lin/config.yaml", MOD + "os:\n  name: linux\n")
    r = rig("plan", cfg, "--module", "lin")
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "validation_failed"
    files = {f["path"]: f for f in e["details"]["files"]}
    assert "preferences[0].min_version: unknown version 'nope'" in files["sys/p.yaml"]["errors"]


# ------------------------------------------------------------ ordering

def test_full_action_ordering(rig, cfg, home):
    write(cfg, "sys/module.yaml", MOD + "os:\n  name: macos\n  package_manager: brew\n"
          "  packages: [dockutil, coreutils]\n  applications: [iterm]\n"
          "actions:\n  - type: link\n    source: f\n    destination: ~/f\n"
          "  - type: run\n    source: s.sh\n")
    write(cfg, "sys/f", "x")
    write(cfg, "sys/s.sh", "x")
    write_prefs(cfg, "sys/prefs.yaml", pref("second") + pref("first"))
    write(cfg, "sys/dock.yaml", DOCK + "os: macos\nitems: [Safari]\n")
    m = cfg / "sys"
    out = ok_plan(rig("plan", cfg))
    assert out == {"modules": [{"name": "sys", "actions": [
        {"type": "install_package", "manager": "brew", "package": "coreutils"},
        {"type": "install_package", "manager": "brew", "package": "dockutil"},
        {"type": "install_application", "manager": "brew", "application": "iterm"},
        {"type": "link", "source": str(m / "f"), "destination": str(home / "f"),
         "elevated": False},
        {"type": "run", "source": str(m / "s.sh"), "elevated": False},
        pref_action("second"),
        pref_action("first"),
        {"type": "configure_dock", "items": ["Safari"]},
    ]}]}


# ----------------------------------------------------------- conflicts

def _link(src, dst, atype="link"):
    return f"  - type: {atype}\n    source: {src}\n    destination: {dst}\n"


def test_conflict_spec_example(rig, cfg, home):
    write(cfg, "git/config.yaml", MOD + "actions:\n" + _link("gitconfig", "~/.gitconfig"))
    write(cfg, "git/gitconfig", "x")
    write(cfg, "tools/config.yaml", MOD + "actions:\n" + _link("gitconfig", "~/.gitconfig", "copy"))
    write(cfg, "tools/gitconfig", "x")
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "conflict", "conflicts": [{
        "destination": str(home / ".gitconfig"),
        "sources": [
            {"module": "git", "type": "link", "source": str(cfg / "git/gitconfig")},
            {"module": "tools", "type": "copy", "source": str(cfg / "tools/gitconfig")},
        ]}]}


def test_conflict_within_module_and_sorting(rig, cfg, home):
    write(cfg, "m/config.yaml", MOD + "actions:\n"
          + _link("b", "/opt/x/zfile", "copy")
          + _link("a", "/opt/x/zfile")
          + _link("c", "/opt/x/afile")
          + _link("a", "/opt/x/afile", "copy")
          + _link("a", "/opt/x/afile")
          + _link("c", "/opt/x/unique"))
    for n in "abc":
        write(cfg, f"m/{n}", "x")
    write(cfg, "a/config.yaml", MOD + "actions:\n" + _link("z", "/opt/x/zfile"))
    write(cfg, "a/z", "x")
    m = cfg / "m"
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "conflict", "conflicts": [
        {"destination": "/opt/x/afile", "sources": [
            {"module": "m", "type": "copy", "source": str(m / "a")},
            {"module": "m", "type": "link", "source": str(m / "a")},
            {"module": "m", "type": "link", "source": str(m / "c")},
        ]},
        {"destination": "/opt/x/zfile", "sources": [
            {"module": "a", "type": "link", "source": str(cfg / "a/z")},
            {"module": "m", "type": "link", "source": str(m / "a")},
            {"module": "m", "type": "copy", "source": str(m / "b")},
        ]},
    ]}


def test_conflict_resolved_paths_tilde_vs_absolute(rig, cfg, home):
    write(cfg, "a/config.yaml", MOD + "actions:\n" + _link("f", "~/dir/f"))
    write(cfg, "a/f", "x")
    write(cfg, "b/config.yaml", MOD + "actions:\n" + _link("f", f"{home}/dir/f", "copy"))
    write(cfg, "b/f", "x")
    r = rig("plan", cfg)
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "conflict"
    assert [c["destination"] for c in e["conflicts"]] == [str(home / "dir/f")]


def test_conflict_via_hidden_and_wildcard(rig, cfg, home):
    write(cfg, "a/config.yaml", MOD + "actions:\n"
          "  - type: link\n    source: \"*\"\n    destination: ~/\n    hidden: true\n")
    write(cfg, "a/bashrc", "x")
    write(cfg, "b/config.yaml", MOD + "actions:\n" + _link("rc", "~/.bashrc", "copy"))
    write(cfg, "b/rc", "x")
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.err_json() == {"error": "conflict", "conflicts": [{
        "destination": str(home / ".bashrc"),
        "sources": [
            {"module": "a", "type": "link", "source": str(cfg / "a/bashrc")},
            {"module": "b", "type": "copy", "source": str(cfg / "b/rc")},
        ]}]}


def test_run_actions_do_not_conflict(rig, cfg, home):
    write(cfg, "a/config.yaml", MOD + "actions:\n"
          "  - type: run\n    source: s\n    destination: ~/same\n"
          "  - type: run\n    source: s\n    destination: ~/same\n")
    write(cfg, "a/s", "x")
    write(cfg, "b/config.yaml", MOD + "actions:\n" + _link("f", "~/same"))
    write(cfg, "b/f", "x")
    write_prefs(cfg, "c/p.yaml", pref("x") + pref("x"))
    out = ok_plan(rig("plan", cfg))
    assert names(out) == ["a", "b", "c"]


def test_conflict_avoided_by_module_filter(rig, cfg, home):
    write(cfg, "git/config.yaml", MOD + "actions:\n" + _link("f", "~/.gitconfig"))
    write(cfg, "git/f", "x")
    write(cfg, "tools/config.yaml", MOD + "actions:\n" + _link("f", "~/.gitconfig", "copy"))
    write(cfg, "tools/f", "x")
    out = ok_plan(rig("plan", cfg, "--module", "git"))
    assert names(out) == ["git"]


def test_conflict_avoided_by_os_filter(rig, cfg, home):
    write(cfg, "mac/config.yaml", MOD + "os:\n  name: macos\nactions:\n" + _link("f", "~/.x"))
    write(cfg, "mac/f", "x")
    write(cfg, "lin/config.yaml", MOD + "os:\n  name: linux\nactions:\n" + _link("f", "~/.x"))
    write(cfg, "lin/f", "x")
    out = ok_plan(rig("plan", cfg, "--os", "linux"))
    assert names(out) == ["lin"]
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"


def test_validation_precedes_conflict(rig, cfg, home):
    write(cfg, "a/config.yaml", MOD + "actions:\n" + _link("f", "~/.x"))
    write(cfg, "a/f", "x")
    write(cfg, "b/config.yaml", MOD + "actions:\n" + _link("f", "~/.x"))
    write(cfg, "b/f", "x")
    write(cfg, "c/dock.yaml", DOCK + "items: [Safari]\n")
    r = rig("plan", cfg)
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "validation_failed"
    files = {f["path"]: f for f in e["details"]["files"]}
    assert "dock: 'os' is required and must be 'macos'" in files["c/dock.yaml"]["errors"]
