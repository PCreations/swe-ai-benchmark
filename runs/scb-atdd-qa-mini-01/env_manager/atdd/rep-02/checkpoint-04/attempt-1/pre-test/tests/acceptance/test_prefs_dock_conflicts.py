"""Checkpoint: preferences schema, dock schema, --os-version, conflict detection."""
import pytest

from conftest import run_rig, write

VERSIONS = [
    "yosemite", "el_capitan", "sierra", "high_sierra", "mojave",
    "catalina", "big_sur", "monterey", "ventura", "sonoma",
]


def module(root, name, cfg, files=(), cfg_name="module.json"):
    d = root / name
    full = {"version": "1", "schema": "module"}
    full.update(cfg)
    write(d / cfg_name, full)
    for f in files:
        write(d / f, "content")
    return d


def prefs(root, name, entries, cfg_name="preferences.json"):
    d = root / name
    write(d / cfg_name, {"version": "1", "schema": "preferences", "preferences": entries})
    return d


def dock(root, name, items, os_name="macos", cfg_name="dock.json", extra=None):
    d = root / name
    cfg = {"version": "1", "schema": "dock", "items": items}
    if os_name is not None:
        cfg["os"] = os_name
    if extra:
        cfg.update(extra)
    write(d / cfg_name, cfg)
    return d


def pref(name="P", **kw):
    p = {
        "name": name,
        "domain": "com.apple.dock",
        "key": "k-" + name,
        "value": False,
        "value_type": "bool",
        "apply_command": "defaults write com.apple.dock k-%s -bool false" % name,
    }
    p.update(kw)
    return p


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


def plan_ok(args, home):
    r = run_rig(["plan"] + [str(a) for a in args], home)
    assert r.code == 0, r.stderr
    return r.out_json()


def validate_errors(root, home, path):
    r = run_rig(["validate", root], home)
    assert r.code == 1, r.stdout
    data = r.out_json()
    assert data["valid"] is False
    entry = [f for f in data["files"] if f["path"] == path][0]
    assert entry["valid"] is False
    return entry["errors"]


# ---------------------------------------------------------------- preferences


def test_preference_full_action_shape(env):
    root, home = env
    p = pref(
        "Disable dock auto-rearranging",
        key="mru-spaces",
        check_command="defaults read com.apple.dock mru-spaces",
        expected_state="0",
        min_version="mojave",
        max_version="ventura",
        enabled=True,
    )
    prefs(root, "system", [p])
    data = plan_ok([root], home)
    assert data == {"modules": [{"name": "system", "actions": [pref_action(p)]}]}
    assert list(data["modules"][0]["actions"][0].keys())  # sanity
    a = data["modules"][0]["actions"][0]
    assert a["check_command"] == "defaults read com.apple.dock mru-spaces"
    assert a["expected_state"] == "0"
    assert "min_version" not in a and "max_version" not in a and "enabled" not in a


def test_preference_omits_check_and_expected_when_absent(env):
    root, home = env
    p1 = pref("a")
    p2 = pref("b", check_command="defaults read x")
    prefs(root, "system", [p1, p2])
    acts = plan_ok([root], home)["modules"][0]["actions"]
    assert acts[0] == pref_action(p1)
    assert "check_command" not in acts[0] and "expected_state" not in acts[0]
    assert acts[1]["check_command"] == "defaults read x"
    assert "expected_state" not in acts[1]


def test_preference_values_preserved(env):
    root, home = env
    entries = [
        pref("b", value=False, value_type="bool"),
        pref("i", value=42, value_type="int"),
        pref("s", value="YES", value_type="string"),
        pref("f", value=1.5, value_type="float"),
    ]
    prefs(root, "system", entries)
    acts = plan_ok([root], home)["modules"][0]["actions"]
    assert [(a["value"], a["value_type"]) for a in acts] == [
        (False, "bool"), (42, "int"), ("YES", "string"), (1.5, "float")
    ]
    assert acts[0]["value"] is False
    assert isinstance(acts[1]["value"], int) and not isinstance(acts[1]["value"], bool)


def test_preferences_keep_config_order(env):
    root, home = env
    entries = [pref("zeta"), pref("alpha"), pref("mid")]
    prefs(root, "system", entries)
    acts = plan_ok([root], home)["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["zeta", "alpha", "mid"]


def test_disabled_preference_omitted(env):
    root, home = env
    entries = [pref("on"), pref("off", enabled=False), pref("explicit", enabled=True)]
    prefs(root, "system", entries)
    acts = plan_ok([root], home)["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["on", "explicit"]


def test_preferences_only_directory_is_module(env):
    root, home = env
    prefs(root, "a/prefs", [pref("x")])
    data = plan_ok([root], home)
    assert [m["name"] for m in data["modules"]] == ["a/prefs"]


def test_preferences_merge_into_module_in_same_dir(env):
    root, home = env
    d = module(
        root,
        "system",
        {
            "os": {"name": "macos", "package_manager": "brew", "packages": ["dockutil"]},
            "actions": [{"type": "link", "source": "f", "destination": "~/.f"}],
        },
        files=["f"],
    )
    p1, p2 = pref("one"), pref("two")
    prefs(root, "system", [p1, p2])
    dock(root, "system", ["Safari", "Finder"])
    data = plan_ok([root, "--os", "macos"], home)
    assert data == {
        "modules": [
            {
                "name": "system",
                "actions": [
                    {"type": "install_package", "manager": "brew", "package": "dockutil"},
                    {"type": "link", "source": str(d / "f"), "destination": str(home / ".f"), "elevated": False},
                    pref_action(p1),
                    pref_action(p2),
                    {"type": "configure_dock", "items": ["Safari", "Finder"]},
                ],
            }
        ]
    }


def test_spec_example_yaml(env):
    root, home = env
    write(
        root / "system" / "module.yaml",
        """version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - dockutil
""",
    )
    write(
        root / "system" / "preferences.yaml",
        """version: "1"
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
""",
    )
    data = plan_ok([root, "--os", "macos", "--os-version", "catalina"], home)
    assert data == {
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


# ---------------------------------------------------------------- os-version


@pytest.mark.parametrize("version", VERSIONS)
def test_os_version_range_filtering(env, version):
    root, home = env
    entries = [
        pref("range", min_version="mojave", max_version="ventura"),
        pref("min_only", min_version="big_sur"),
        pref("max_only", max_version="sierra"),
        pref("any"),
        pref("disabled", enabled=False),
    ]
    prefs(root, "system", entries)
    idx = VERSIONS.index(version)
    expected = []
    if VERSIONS.index("mojave") <= idx <= VERSIONS.index("ventura"):
        expected.append("range")
    if idx >= VERSIONS.index("big_sur"):
        expected.append("min_only")
    if idx <= VERSIONS.index("sierra"):
        expected.append("max_only")
    expected.append("any")
    acts = plan_ok([root, "--os-version", version], home)["modules"][0]["actions"]
    assert [a["name"] for a in acts] == expected


def test_no_os_version_includes_all_enabled(env):
    root, home = env
    entries = [
        pref("range", min_version="mojave", max_version="ventura"),
        pref("old", max_version="yosemite"),
        pref("new", min_version="sonoma"),
        pref("disabled", enabled=False),
    ]
    prefs(root, "system", entries)
    acts = plan_ok([root], home)["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["range", "old", "new"]


def test_os_version_filtering_all_leaves_empty_module(env):
    root, home = env
    prefs(root, "system", [pref("new", min_version="sonoma")])
    data = plan_ok([root, "--os-version", "sierra"], home)
    assert data == {"modules": [{"name": "system", "actions": []}]}


def test_os_version_does_not_affect_other_actions(env):
    root, home = env
    module(root, "m", {"os": {"name": "macos", "package_manager": "brew", "packages": ["git"]}})
    data = plan_ok([root, "--os-version", "sierra"], home)
    assert data == {
        "modules": [{"name": "m", "actions": [{"type": "install_package", "manager": "brew", "package": "git"}]}]
    }


def test_unknown_os_version_error(env):
    root, home = env
    prefs(root, "system", [pref("x")])
    r = run_rig(["plan", root, "--os-version", "tiger"], home)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "unknown_os_version", "details": "unknown version 'tiger'"}


# ---------------------------------------------------------------- dock


def test_dock_action_preserves_order(env):
    root, home = env
    items = ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"]
    dock(root, "dock", items)
    data = plan_ok([root], home)
    assert data == {"modules": [{"name": "dock", "actions": [{"type": "configure_dock", "items": items}]}]}


def test_dock_yaml(env):
    root, home = env
    write(
        root / "desk" / "dock.yaml",
        """version: "1"
schema: "dock"

os: macos

items:
  - Launchpad
  - Safari
  - System Preferences
""",
    )
    data = plan_ok([root, "--os", "macos"], home)
    assert data == {
        "modules": [
            {"name": "desk", "actions": [{"type": "configure_dock", "items": ["Launchpad", "Safari", "System Preferences"]}]}
        ]
    }


def test_dock_only_module_excluded_by_os_linux(env):
    root, home = env
    dock(root, "dock", ["Safari"])
    module(root, "other", {"os": {"name": "linux", "package_manager": "apt", "packages": ["git"]}})
    data = plan_ok([root, "--os", "linux"], home)
    assert [m["name"] for m in data["modules"]] == ["other"]
    data = plan_ok([root, "--os", "macos"], home)
    assert data == {"modules": [{"name": "dock", "actions": [{"type": "configure_dock", "items": ["Safari"]}]}]}


def test_dock_with_module_filter(env):
    root, home = env
    dock(root, "dock", ["Safari"])
    prefs(root, "system", [pref("x")])
    data = plan_ok([root, "--module", "system"], home)
    assert [m["name"] for m in data["modules"]] == ["system"]
    data = plan_ok([root, "--module", "dock"], home)
    assert [m["name"] for m in data["modules"]] == ["dock"]


# ---------------------------------------------------------------- validation


def test_preferences_and_dock_configs_validate(env):
    root, home = env
    prefs(root, "system", [pref("x", min_version="sierra", max_version="sierra")])
    dock(root, "dock", ["Safari"])
    r = run_rig(["validate", root], home)
    assert r.code == 0, r.stdout
    data = r.out_json()
    assert data["valid"] is True
    assert {f["path"] for f in data["files"]} == {"system/preferences.json", "dock/dock.json"}
    assert all(f["valid"] for f in data["files"])


def test_unrecognized_schema_message(env):
    root, home = env
    write(root / "m" / "rig.json", {"version": "1", "schema": "widgets"})
    errs = validate_errors(root, home, "m/rig.json")
    assert "schema: unrecognized schema 'widgets'" in errs


def test_invalid_value_type(env):
    root, home = env
    prefs(root, "system", [pref("ok"), pref("bad", value_type="dict")])
    errs = validate_errors(root, home, "system/preferences.json")
    assert "preferences[1].value_type: must be 'bool', 'int', 'string', or 'float', got 'dict'" in errs


def test_unknown_min_version(env):
    root, home = env
    prefs(root, "system", [pref("bad", min_version="tiger")])
    errs = validate_errors(root, home, "system/preferences.json")
    assert "preferences[0].min_version: unknown version 'tiger'" in errs


def test_unknown_max_version(env):
    root, home = env
    prefs(root, "system", [pref("a"), pref("b"), pref("bad", max_version="leopard")])
    errs = validate_errors(root, home, "system/preferences.json")
    assert "preferences[2].max_version: unknown version 'leopard'" in errs


def test_min_later_than_max(env):
    root, home = env
    prefs(root, "system", [pref("bad", min_version="sonoma", max_version="mojave")])
    errs = validate_errors(root, home, "system/preferences.json")
    assert "preferences[0]: min_version 'sonoma' is later than max_version 'mojave'" in errs


@pytest.mark.parametrize("field", ["name", "domain", "key", "value", "value_type", "apply_command"])
def test_preference_required_fields(env, field):
    root, home = env
    p = pref("x")
    del p[field]
    prefs(root, "system", [p])
    errs = validate_errors(root, home, "system/preferences.json")
    assert any(e.startswith("preferences[0]") and field in e for e in errs), errs


@pytest.mark.parametrize("os_name", [None, "linux"])
def test_dock_os_required_macos(env, os_name):
    root, home = env
    dock(root, "dock", ["Safari"], os_name=os_name)
    errs = validate_errors(root, home, "dock/dock.json")
    assert "dock: 'os' is required and must be 'macos'" in errs


@pytest.mark.parametrize("items", [[], "Safari", ["Safari", 3], None])
def test_dock_items_must_be_nonempty_string_list(env, items):
    root, home = env
    d = root / "dock"
    cfg = {"version": "1", "schema": "dock", "os": "macos"}
    if items is not None:
        cfg["items"] = items
    write(d / "dock.json", cfg)
    errs = validate_errors(root, home, "dock/dock.json")
    assert errs


def test_multiple_dock_configs_invalid(env):
    root, home = env
    dock(root, "a", ["Safari"])
    dock(root, "b", ["Finder"])
    module(root, "c", {"os": {"name": "linux"}})
    r = run_rig(["validate", root], home)
    assert r.code == 1
    data = r.out_json()
    assert data["valid"] is False
    files = {f["path"]: f for f in data["files"]}
    msg = "multiple 'dock' schemas found — only one is allowed"
    assert msg in files["a/dock.json"]["errors"]
    assert msg in files["b/dock.json"]["errors"]
    assert files["c/module.json"]["valid"] is True


def test_plan_validates_before_filters(env):
    root, home = env
    dock(root, "a", ["Safari"])
    dock(root, "b", ["Finder"])
    module(root, "c", {"os": {"name": "linux"}})
    r = run_rig(["plan", root, "--os", "linux", "--module", "c"], home)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "validation_failed"
    files = {f["path"]: f for f in err["details"]["files"]}
    assert files["a/dock.json"]["valid"] is False


def test_plan_invalid_preference_fails_even_if_filtered(env):
    root, home = env
    prefs(root, "system", [pref("bad", value_type="dict")])
    module(root, "c", {"os": {"name": "linux"}})
    r = run_rig(["plan", root, "--module", "c"], home)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


# ---------------------------------------------------------------- conflicts


def test_conflict_across_modules(env):
    root, home = env
    g = module(root, "git", {"actions": [{"type": "link", "source": "gitconfig", "destination": "~/.gitconfig"}]},
               files=["gitconfig"])
    t = module(root, "tools", {"actions": [{"type": "copy", "source": "gitconfig", "destination": "~/.gitconfig"}]},
               files=["gitconfig"])
    r = run_rig(["plan", root], home)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {
        "error": "conflict",
        "conflicts": [
            {
                "destination": str(home / ".gitconfig"),
                "sources": [
                    {"module": "git", "type": "link", "source": str(g / "gitconfig")},
                    {"module": "tools", "type": "copy", "source": str(t / "gitconfig")},
                ],
            }
        ],
    }


def test_conflict_resolved_paths_hidden_and_tilde(env):
    root, home = env
    a = module(root, "a", {"actions": [{"type": "link", "source": "zshrc", "destination": "~/zshrc", "hidden": True}]},
               files=["zshrc"])
    b = module(root, "b", {"actions": [{"type": "link", "source": "z", "destination": str(home / ".zshrc")}]},
               files=["z"])
    r = run_rig(["plan", root], home)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert err["conflicts"] == [
        {
            "destination": str(home / ".zshrc"),
            "sources": [
                {"module": "a", "type": "link", "source": str(a / "zshrc")},
                {"module": "b", "type": "link", "source": str(b / "z")},
            ],
        }
    ]


def test_conflict_within_module_and_sorting(env):
    root, home = env
    m = module(
        root,
        "m",
        {
            "actions": [
                {"type": "link", "source": "y", "destination": "/opt/zz"},
                {"type": "copy", "source": "x", "destination": "/opt/zz"},
                {"type": "copy", "source": "b", "destination": "/opt/aa"},
                {"type": "link", "source": "a", "destination": "/opt/aa"},
            ]
        },
        files=["x", "y", "a", "b"],
    )
    k = module(root, "k", {"actions": [{"type": "copy", "source": "q", "destination": "/opt/zz"}]}, files=["q"])
    r = run_rig(["plan", root], home)
    assert r.code == 1
    err = r.err_json()
    assert err == {
        "error": "conflict",
        "conflicts": [
            {
                "destination": "/opt/aa",
                "sources": [
                    {"module": "m", "type": "link", "source": str(m / "a")},
                    {"module": "m", "type": "copy", "source": str(m / "b")},
                ],
            },
            {
                "destination": "/opt/zz",
                "sources": [
                    {"module": "k", "type": "copy", "source": str(k / "q")},
                    {"module": "m", "type": "copy", "source": str(m / "x")},
                    {"module": "m", "type": "link", "source": str(m / "y")},
                ],
            },
        ],
    }


def test_conflict_sources_sorted_by_type_when_same_source(env):
    root, home = env
    m = module(
        root,
        "m",
        {
            "actions": [
                {"type": "link", "source": "f", "destination": "/opt/f"},
                {"type": "copy", "source": "f", "destination": "/opt/f"},
            ]
        },
        files=["f"],
    )
    r = run_rig(["plan", root], home)
    assert r.code == 1
    assert r.err_json()["conflicts"] == [
        {
            "destination": "/opt/f",
            "sources": [
                {"module": "m", "type": "copy", "source": str(m / "f")},
                {"module": "m", "type": "link", "source": str(m / "f")},
            ],
        }
    ]


def test_run_actions_do_not_conflict(env):
    root, home = env
    module(root, "a", {"actions": [{"type": "run", "source": "s.sh", "destination": "/opt/x"}]}, files=["s.sh"])
    module(root, "b", {"actions": [{"type": "copy", "source": "x", "destination": "/opt/x"}]}, files=["x"])
    module(root, "c", {"actions": [{"type": "run", "source": "s.sh"}]}, files=["s.sh"])
    module(root, "d", {"actions": [{"type": "run", "source": "s.sh"}]}, files=["s.sh"])
    data = plan_ok([root], home)
    assert [m["name"] for m in data["modules"]] == ["a", "b", "c", "d"]


def test_duplicate_preferences_do_not_conflict(env):
    root, home = env
    prefs(root, "a", [pref("same")])
    prefs(root, "b", [pref("same")])
    data = plan_ok([root], home)
    assert [m["name"] for m in data["modules"]] == ["a", "b"]


def test_conflict_checked_after_module_filter(env):
    root, home = env
    module(root, "git", {"actions": [{"type": "link", "source": "g", "destination": "/opt/g"}]}, files=["g"])
    module(root, "tools", {"actions": [{"type": "copy", "source": "g", "destination": "/opt/g"}]}, files=["g"])
    data = plan_ok([root, "--module", "git"], home)
    assert [m["name"] for m in data["modules"]] == ["git"]


def test_conflict_checked_after_os_filter(env):
    root, home = env
    module(root, "mac", {"os": {"name": "macos"}, "actions": [{"type": "link", "source": "g", "destination": "/opt/g"}]},
           files=["g"])
    module(root, "lin", {"os": {"name": "linux"}, "actions": [{"type": "copy", "source": "g", "destination": "/opt/g"}]},
           files=["g"])
    data = plan_ok([root, "--os", "linux"], home)
    assert [m["name"] for m in data["modules"]] == ["lin"]
    r = run_rig(["plan", root], home)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"
