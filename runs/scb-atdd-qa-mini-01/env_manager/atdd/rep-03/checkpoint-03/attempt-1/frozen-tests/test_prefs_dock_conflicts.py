"""Acceptance tests: preferences schema, dock schema, OS version filtering, conflicts."""
import os

MOD = 'version: "1"\nschema: "module"\n'
PREFS_HDR = 'version: "1"\nschema: "preferences"\npreferences:\n'
DOCK_HDR = 'version: "1"\nschema: "dock"\n'

VERSIONS = [
    "yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
    "catalina", "big_sur", "monterey", "ventura", "sonoma",
]


def rp(p):
    return os.path.realpath(str(p))


def file_errors(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f.get("errors") or []
    raise AssertionError(f"{path} not in {payload}")


def pref(name, extra="", key="k", value="true", value_type="bool",
         apply="defaults write d k -bool true", domain="com.apple.dock"):
    s = (
        f'  - name: "{name}"\n'
        f"    domain: {domain}\n"
        f"    key: {key}\n"
        f"    value: {value}\n"
        f"    value_type: {value_type}\n"
        f'    apply_command: "{apply}"\n'
    )
    for line in extra.splitlines():
        if line.strip():
            s += "    " + line + "\n"
    return s


def module_by_name(plan, name):
    for m in plan["modules"]:
        if m["name"] == name:
            return m
    raise AssertionError(f"module {name} not in {plan}")


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------

SYSTEM_MODULE = (
    MOD + "os:\n  name: macos\n  package_manager: brew\n  packages:\n    - dockutil\n"
)
SYSTEM_PREFS = (
    PREFS_HDR
    + '  - name: "Disable auto-rearranging"\n'
    "    domain: com.apple.dock\n"
    "    key: mru-spaces\n"
    "    value: false\n"
    "    value_type: bool\n"
    '    apply_command: "defaults write com.apple.dock mru-spaces -bool false"\n'
    "    min_version: mojave\n"
    '  - name: "Show battery percentage"\n'
    "    domain: com.apple.menuextra.battery\n"
    "    key: ShowPercent\n"
    '    value: "YES"\n'
    "    value_type: string\n"
    '    apply_command: "defaults write com.apple.menuextra.battery ShowPercent -string YES"\n'
    "    enabled: false\n"
)


def test_spec_example(rig, tree):
    tree("system/module.yaml", SYSTEM_MODULE)
    tree("system/preferences.yaml", SYSTEM_PREFS)
    r = rig("plan", tree.base, "--os", "macos", "--os-version", "catalina")
    assert r.code == 0, r.stderr
    assert r.out_json() == {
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


def test_spec_example_validates(rig, tree):
    tree("system/module.yaml", SYSTEM_MODULE)
    tree("system/preferences.yaml", SYSTEM_PREFS)
    r = rig("validate", tree.base)
    assert r.code == 0, r.stdout
    assert r.out_json() == {
        "valid": True,
        "files": [
            {"path": "system/module.yaml", "valid": True},
            {"path": "system/preferences.yaml", "valid": True},
        ],
    }


# ---------------------------------------------------------------------------
# set_preference action shape
# ---------------------------------------------------------------------------

def test_set_preference_full_fields(rig, tree):
    tree(
        "sys/prefs.yaml",
        PREFS_HDR
        + '  - name: "Disable dock auto-rearranging"\n'
        "    domain: com.apple.dock\n"
        "    key: mru-spaces\n"
        "    value: false\n"
        "    value_type: bool\n"
        '    check_command: "defaults read com.apple.dock mru-spaces"\n'
        '    expected_state: "0"\n'
        '    apply_command: "defaults write com.apple.dock mru-spaces -bool false"\n'
        "    min_version: mojave\n"
        "    max_version: ventura\n"
        "    enabled: true\n",
    )
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "modules": [
            {
                "name": "sys",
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


def test_set_preference_check_without_expected_state(rig, tree):
    tree(
        "sys/prefs.yaml",
        PREFS_HDR + pref("A", extra='check_command: "defaults read d k"'),
    )
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    a = r.out_json()["modules"][0]["actions"][0]
    assert a["check_command"] == "defaults read d k"
    assert "expected_state" not in a


def test_set_preference_no_check_command_omits_both(rig, tree):
    tree("sys/prefs.yaml", PREFS_HDR + pref("A"))
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    a = r.out_json()["modules"][0]["actions"][0]
    assert "check_command" not in a
    assert "expected_state" not in a
    assert set(a) == {"type", "name", "domain", "key", "value", "value_type", "apply_command"}


def test_set_preference_values_preserved(rig, tree):
    tree(
        "sys/prefs.yaml",
        PREFS_HDR
        + pref("I", key="i", value="42", value_type="int")
        + pref("F", key="f", value="0.5", value_type="float")
        + pref("S", key="s", value='"YES"', value_type="string")
        + pref("B", key="b", value="true", value_type="bool"),
    )
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [(a["name"], a["value"], a["value_type"]) for a in acts] == [
        ("I", 42, "int"),
        ("F", 0.5, "float"),
        ("S", "YES", "string"),
        ("B", True, "bool"),
    ]
    assert isinstance(acts[0]["value"], int) and not isinstance(acts[0]["value"], bool)
    assert isinstance(acts[1]["value"], float)


def test_preferences_config_order_kept(rig, tree):
    tree(
        "sys/prefs.yaml",
        PREFS_HDR + pref("Zeta", key="z") + pref("Alpha", key="a") + pref("Mid", key="m"),
    )
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert [a["name"] for a in r.out_json()["modules"][0]["actions"]] == ["Zeta", "Alpha", "Mid"]


def test_disabled_preference_omitted(rig, tree):
    tree(
        "sys/prefs.yaml",
        PREFS_HDR + pref("On", key="a") + pref("Off", key="b", extra="enabled: false")
        + pref("Explicit", key="c", extra="enabled: true"),
    )
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert [a["name"] for a in r.out_json()["modules"][0]["actions"]] == ["On", "Explicit"]


def test_preferences_only_module_appears(rig, tree):
    tree("a/c.yaml", MOD)
    tree("prefs_only/p.yaml", PREFS_HDR + pref("X"))
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["a", "prefs_only"]


def test_preferences_only_module_all_disabled_still_appears(rig, tree):
    tree("p/p.yaml", PREFS_HDR + pref("X", extra="enabled: false"))
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "p", "actions": []}]}


# ---------------------------------------------------------------------------
# OS version filtering
# ---------------------------------------------------------------------------

def _ranged_tree(tree):
    tree(
        "sys/prefs.yaml",
        PREFS_HDR
        + pref("Ranged", key="r", extra="min_version: mojave\nmax_version: ventura")
        + pref("MinOnly", key="mn", extra="min_version: big_sur")
        + pref("MaxOnly", key="mx", extra="max_version: sierra")
        + pref("Any", key="any")
        + pref("Single", key="s", extra="min_version: catalina\nmax_version: catalina"),
    )


def test_os_version_inclusive_ranges(rig, tree):
    _ranged_tree(tree)
    expected = {
        "yosemite": ["MaxOnly", "Any"],
        "el_capitan": ["MaxOnly", "Any"],
        "sierra": ["MaxOnly", "Any"],
        "high_sierra": ["Any"],
        "mojave": ["Ranged", "Any"],
        "catalina": ["Ranged", "Any", "Single"],
        "big_sur": ["Ranged", "MinOnly", "Any"],
        "monterey": ["Ranged", "MinOnly", "Any"],
        "ventura": ["Ranged", "MinOnly", "Any"],
        "sonoma": ["MinOnly", "Any"],
    }
    for v in VERSIONS:
        r = rig("plan", tree.base, "--os-version", v)
        assert r.code == 0, (v, r.stderr)
        names = [a["name"] for a in r.out_json()["modules"][0]["actions"]]
        assert names == expected[v], (v, names)


def test_no_os_version_includes_all_enabled(rig, tree):
    _ranged_tree(tree)
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    names = [a["name"] for a in r.out_json()["modules"][0]["actions"]]
    assert names == ["Ranged", "MinOnly", "MaxOnly", "Any", "Single"]


def test_os_version_filters_all_module_still_present(rig, tree):
    tree("p/p.yaml", PREFS_HDR + pref("X", extra="min_version: sonoma"))
    r = rig("plan", tree.base, "--os-version", "mojave")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "p", "actions": []}]}


def test_os_version_does_not_affect_other_actions(rig, tree):
    tree("m/f", "x")
    tree(
        "m/c.yaml",
        MOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [git]\n"
        + "actions:\n  - type: link\n    source: f\n    destination: /opt/f\n",
    )
    tree("m/p.yaml", PREFS_HDR + pref("X", extra="max_version: sierra"))
    r = rig("plan", tree.base, "--os-version", "sonoma")
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["install_package", "link"]


def test_unknown_os_version(rig, tree):
    tree("p/p.yaml", PREFS_HDR + pref("X"))
    r = rig("plan", tree.base, "--os-version", "tiger")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "unknown_os_version", "details": "unknown version 'tiger'"}


# ---------------------------------------------------------------------------
# Dock
# ---------------------------------------------------------------------------

DOCK = DOCK_HDR + "os: macos\nitems:\n  - Launchpad\n  - Safari\n  - Firefox\n  - iTerm\n  - System Preferences\n"


def test_configure_dock_action(rig, tree):
    tree("desk/dock.yaml", DOCK)
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "modules": [
            {
                "name": "desk",
                "actions": [
                    {
                        "type": "configure_dock",
                        "items": ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"],
                    }
                ],
            }
        ]
    }


def test_dock_item_order_preserved(rig, tree):
    tree("desk/dock.yaml", DOCK_HDR + "os: macos\nitems: [Zed, Alpha, Mail]\n")
    r = rig("plan", tree.base, "--os", "macos")
    assert r.code == 0, r.stderr
    assert r.out_json()["modules"][0]["actions"] == [
        {"type": "configure_dock", "items": ["Zed", "Alpha", "Mail"]}
    ]


def test_dock_os_filter_linux_excludes_dock_only_module(rig, tree):
    tree("a/c.yaml", MOD)
    tree("desk/dock.yaml", DOCK)
    r = rig("plan", tree.base, "--os", "linux")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "a", "actions": []}]}


def test_dock_os_filter_macos_includes(rig, tree):
    tree("desk/dock.yaml", DOCK)
    r = rig("plan", tree.base, "--os", "macos")
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["desk"]
    assert r.out_json()["modules"][0]["actions"][0]["type"] == "configure_dock"


def test_dock_module_filter(rig, tree):
    tree("a/c.yaml", MOD)
    tree("desk/dock.yaml", DOCK)
    r = rig("plan", tree.base, "--module", "a")
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["a"]
    r = rig("plan", tree.base, "--module", "desk")
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["desk"]


# ---------------------------------------------------------------------------
# Action ordering
# ---------------------------------------------------------------------------

def test_full_action_ordering(rig, tree, home):
    tree("system/f", "x")
    tree(
        "system/module.yaml",
        MOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [dockutil]\n"
        + "  applications: [iterm2]\n"
        + "actions:\n  - type: link\n    source: f\n    destination: ~/f\n",
    )
    tree("system/prefs.yaml", PREFS_HDR + pref("P2", key="b") + pref("P1", key="a"))
    tree("system/dock.yaml", DOCK_HDR + "os: macos\nitems: [Safari]\n")
    r = rig("plan", tree.base, "--os", "macos")
    assert r.code == 0, r.stderr
    plan = r.out_json()
    assert [m["name"] for m in plan["modules"]] == ["system"]
    acts = plan["modules"][0]["actions"]
    assert [a["type"] for a in acts] == [
        "install_package", "install_application", "link",
        "set_preference", "set_preference", "configure_dock",
    ]
    assert [a["name"] for a in acts if a["type"] == "set_preference"] == ["P2", "P1"]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def test_unrecognized_schema_message(rig, tree):
    tree("g/c.yaml", 'version: "1"\nschema: "bogus"\n')
    r = rig("validate", tree.base)
    assert r.code == 1
    assert "schema: unrecognized schema 'bogus'" in file_errors(r.out_json(), "g/c.yaml")


def test_preferences_and_dock_schema_recognized(rig, tree):
    tree("p/p.yaml", PREFS_HDR + pref("X"))
    tree("d/d.yaml", DOCK)
    r = rig("validate", tree.base)
    assert r.code == 0, r.stdout
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "d/d.yaml", "valid": True}, {"path": "p/p.yaml", "valid": True}],
    }


def test_bad_value_type(rig, tree):
    tree("p/p.yaml", PREFS_HDR + pref("A", key="a") + pref("B", key="b", value_type="dict"))
    r = rig("validate", tree.base)
    assert r.code == 1
    assert (
        "preferences[1].value_type: must be 'bool', 'int', 'string', or 'float', got 'dict'"
        in file_errors(r.out_json(), "p/p.yaml")
    )


def test_unknown_min_max_version(rig, tree):
    tree(
        "p/p.yaml",
        PREFS_HDR + pref("A", extra="min_version: tiger") + pref("B", extra="max_version: leopard"),
    )
    r = rig("validate", tree.base)
    assert r.code == 1
    e = file_errors(r.out_json(), "p/p.yaml")
    assert "preferences[0].min_version: unknown version 'tiger'" in e
    assert "preferences[1].max_version: unknown version 'leopard'" in e


def test_min_later_than_max(rig, tree):
    tree("p/p.yaml", PREFS_HDR + pref("A", extra="min_version: sonoma\nmax_version: mojave"))
    r = rig("validate", tree.base)
    assert r.code == 1
    assert (
        "preferences[0]: min_version 'sonoma' is later than max_version 'mojave'"
        in file_errors(r.out_json(), "p/p.yaml")
    )


def test_min_equal_max_valid(rig, tree):
    tree("p/p.yaml", PREFS_HDR + pref("A", extra="min_version: mojave\nmax_version: mojave"))
    r = rig("validate", tree.base)
    assert r.code == 0, r.stdout


def test_missing_required_preference_fields_invalid(rig, tree):
    for field in ("name", "domain", "key", "value", "value_type", "apply_command"):
        full = {
            "name": '"A"', "domain": "d", "key": "k", "value": "true",
            "value_type": "bool", "apply_command": '"x"',
        }
        del full[field]
        body = "  - " + "\n    ".join(f"{k}: {v}" for k, v in full.items()) + "\n"
        tree("p/p.yaml", PREFS_HDR + body)
        r = rig("validate", tree.base)
        assert r.code == 1, (field, r.stdout)
        assert file_errors(r.out_json(), "p/p.yaml"), field


def test_dock_os_required(rig, tree):
    tree("d/d.yaml", DOCK_HDR + "items: [Safari]\n")
    r = rig("validate", tree.base)
    assert r.code == 1
    assert "dock: 'os' is required and must be 'macos'" in file_errors(r.out_json(), "d/d.yaml")


def test_dock_os_must_be_macos(rig, tree):
    tree("d/d.yaml", DOCK_HDR + "os: linux\nitems: [Safari]\n")
    r = rig("validate", tree.base)
    assert r.code == 1
    assert "dock: 'os' is required and must be 'macos'" in file_errors(r.out_json(), "d/d.yaml")


def test_dock_items_invalid(rig, tree):
    for items in ("items: []\n", "items: Safari\n", "items: [Safari, 5]\n", ""):
        tree("d/d.yaml", DOCK_HDR + "os: macos\n" + items)
        r = rig("validate", tree.base)
        assert r.code == 1, (items, r.stdout)
        assert file_errors(r.out_json(), "d/d.yaml"), items


def test_multiple_dock_schemas(rig, tree):
    tree("a/dock.yaml", DOCK)
    tree("b/dock.yaml", DOCK)
    tree("c/c.yaml", MOD)
    r = rig("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    msg = "multiple 'dock' schemas found — only one is allowed"
    assert msg in file_errors(out, "a/dock.yaml")
    assert msg in file_errors(out, "b/dock.yaml")
    assert file_errors(out, "c/c.yaml") == []


def test_multiple_dock_schemas_plan_fails_even_with_filters(rig, tree):
    tree("a/dock.yaml", DOCK)
    tree("b/dock.yaml", DOCK)
    tree("c/c.yaml", MOD + "os:\n  name: linux\n")
    for args in (["--os", "linux"], ["--module", "c"]):
        r = rig("plan", tree.base, *args)
        assert r.code == 1
        assert r.stdout.strip() == ""
        e = r.err_json()
        assert e["error"] == "validation_failed"
        assert e["details"]["valid"] is False


def test_invalid_preferences_fails_plan_even_when_filtered(rig, tree):
    tree("c/c.yaml", MOD)
    tree("p/p.yaml", PREFS_HDR + pref("A", value_type="list"))
    r = rig("plan", tree.base, "--module", "c")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


# ---------------------------------------------------------------------------
# Conflict detection
# ---------------------------------------------------------------------------

def _norm_conflicts(err):
    for c in err["conflicts"]:
        c["destination"] = rp(c["destination"])
        for s in c["sources"]:
            s["source"] = rp(s["source"])
    return err


def test_conflict_across_modules(rig, tree, home):
    b = tree.base
    tree("git/gitconfig", "x")
    tree("git/c.yaml", MOD + "actions:\n  - type: link\n    source: gitconfig\n    destination: ~/.gitconfig\n")
    tree("tools/gitconfig", "y")
    tree("tools/c.yaml", MOD + "actions:\n  - type: copy\n    source: gitconfig\n    destination: ~/.gitconfig\n")
    r = rig("plan", b)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = _norm_conflicts(r.err_json())
    assert err == {
        "error": "conflict",
        "conflicts": [
            {
                "destination": rp(home) + "/.gitconfig",
                "sources": [
                    {"module": "git", "type": "link", "source": rp(b / "git") + "/gitconfig"},
                    {"module": "tools", "type": "copy", "source": rp(b / "tools") + "/gitconfig"},
                ],
            }
        ],
    }


def test_conflict_within_module_and_hidden_resolution(rig, tree, home):
    b = tree.base
    tree("m/a", "x")
    tree("m/b", "x")
    tree(
        "m/c.yaml",
        MOD + "actions:\n"
        + "  - type: link\n    source: b\n    destination: ~/rc\n    hidden: true\n"
        + "  - type: copy\n    source: a\n    destination: ~/.rc\n",
    )
    r = rig("plan", b)
    assert r.code == 1
    err = _norm_conflicts(r.err_json())
    assert err == {
        "error": "conflict",
        "conflicts": [
            {
                "destination": rp(home) + "/.rc",
                "sources": [
                    {"module": "m", "type": "copy", "source": rp(b / "m") + "/a"},
                    {"module": "m", "type": "link", "source": rp(b / "m") + "/b"},
                ],
            }
        ],
    }


def test_conflicts_sorted_and_sources_sorted(rig, tree, home):
    b = tree.base
    for m in ("zz", "aa", "mm"):
        tree(f"{m}/f", "x")
        tree(
            f"{m}/c.yaml",
            MOD + "actions:\n"
            + "  - type: link\n    source: f\n    destination: /opt/zdest\n"
            + "  - type: copy\n    source: f\n    destination: /opt/adest\n",
        )
    tree("solo/f", "x")
    tree("solo/c.yaml", MOD + "actions:\n  - type: link\n    source: f\n    destination: /opt/unique\n")
    r = rig("plan", b)
    assert r.code == 1
    err = _norm_conflicts(r.err_json())
    assert err["error"] == "conflict"
    assert [c["destination"] for c in err["conflicts"]] == [rp("/opt/adest"), rp("/opt/zdest")]
    for c, t in zip(err["conflicts"], ("copy", "link")):
        assert c["sources"] == [
            {"module": m, "type": t, "source": rp(b / m) + "/f"} for m in ("aa", "mm", "zz")
        ]


def test_conflict_sources_sorted_by_source_then_type(rig, tree):
    b = tree.base
    tree("m/b", "x")
    tree("m/a", "x")
    tree(
        "m/c.yaml",
        MOD + "actions:\n"
        + "  - type: link\n    source: b\n    destination: /opt/x\n"
        + "  - type: link\n    source: a\n    destination: /opt/x\n"
        + "  - type: copy\n    source: a\n    destination: /opt/x\n",
    )
    r = rig("plan", b)
    assert r.code == 1
    err = _norm_conflicts(r.err_json())
    m = rp(b / "m")
    assert err["conflicts"] == [
        {
            "destination": rp("/opt/x"),
            "sources": [
                {"module": "m", "type": "copy", "source": m + "/a"},
                {"module": "m", "type": "link", "source": m + "/a"},
                {"module": "m", "type": "link", "source": m + "/b"},
            ],
        }
    ]


def test_run_actions_do_not_conflict(rig, tree):
    tree("a/s", "x")
    tree("a/c.yaml", MOD + "actions:\n  - type: run\n    source: s\n    destination: /opt/x\n")
    tree("b/s", "x")
    tree("b/c.yaml", MOD + "actions:\n  - type: run\n    source: s\n    destination: /opt/x\n"
         + "  - type: link\n    source: s\n    destination: /opt/x\n")
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr


def test_same_package_and_preferences_do_not_conflict(rig, tree):
    tree("a/c.yaml", MOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [git]\n")
    tree("b/c.yaml", MOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [git]\n")
    tree("a/p.yaml", PREFS_HDR + pref("X"))
    tree("b/p.yaml", PREFS_HDR + pref("X"))
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr


def test_conflict_checked_after_module_filter(rig, tree):
    for m in ("a", "b"):
        tree(f"{m}/f", "x")
        tree(f"{m}/c.yaml", MOD + "actions:\n  - type: link\n    source: f\n    destination: /opt/x\n")
    r = rig("plan", tree.base, "--module", "a")
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["a"]
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"


def test_conflict_checked_after_os_filter(rig, tree):
    tree("a/f", "x")
    tree("a/c.yaml", MOD + "os:\n  name: macos\nactions:\n  - type: link\n    source: f\n    destination: /opt/x\n")
    tree("b/f", "x")
    tree("b/c.yaml", MOD + "os:\n  name: linux\nactions:\n  - type: copy\n    source: f\n    destination: /opt/x\n")
    r = rig("plan", tree.base, "--os", "linux")
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["b"]
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"


def test_conflict_with_wildcard_expansion(rig, tree, home):
    b = tree.base
    tree("w/vimrc", "x")
    tree("w/c.yaml", MOD + "actions:\n  - type: copy\n    source: '*'\n    destination: ~/\n")
    tree("v/vimrc", "x")
    tree("v/c.yaml", MOD + "actions:\n  - type: link\n    source: vimrc\n    destination: ~/vimrc\n")
    r = rig("plan", b)
    assert r.code == 1
    err = _norm_conflicts(r.err_json())
    assert err["conflicts"] == [
        {
            "destination": rp(home) + "/vimrc",
            "sources": [
                {"module": "v", "type": "link", "source": rp(b / "v") + "/vimrc"},
                {"module": "w", "type": "copy", "source": rp(b / "w") + "/vimrc"},
            ],
        }
    ]
