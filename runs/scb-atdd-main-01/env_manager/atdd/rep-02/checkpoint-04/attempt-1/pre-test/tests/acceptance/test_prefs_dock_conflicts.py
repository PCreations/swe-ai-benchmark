import json
import os

import pytest


def rp(p):
    return os.path.realpath(str(p))


def files_by_path(out):
    return {f["path"]: f for f in out["files"]}


def errs(entry):
    return entry.get("errors", [])


def pref(name="P", **extra):
    d = {
        "name": name,
        "domain": "com.apple.dock",
        "key": "k-" + name,
        "value": False,
        "value_type": "bool",
        "apply_command": "defaults write com.apple.dock k-%s -bool false" % name,
    }
    d.update(extra)
    return d


def prefs_cfg(*entries):
    return {"version": "1", "schema": "preferences", "preferences": list(entries)}


def dock_cfg(items=("Safari",), os_name="macos"):
    d = {"version": "1", "schema": "dock", "items": list(items)}
    if os_name is not None:
        d["os"] = os_name
    return d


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


def ok(r):
    assert r.code == 0, r.stdout + r.stderr
    return r.out_json()


def mod(out, name):
    for m in out["modules"]:
        if m["name"] == name:
            return m
    raise AssertionError("module %s not in %s" % (name, out))


# ---------------------------------------------------------------- validate


def test_validate_accepts_preferences_and_dock(tree, run):
    tree("system/preferences.yaml", SYSTEM_PREFS)
    tree("system/module.yaml", SYSTEM_MODULE)
    tree("dock/dock.yaml", 'version: "1"\nschema: "dock"\nos: macos\nitems:\n  - Safari\n')
    r = run("validate", tree.base)
    out = ok(r)
    assert out == {
        "valid": True,
        "files": [
            {"path": "dock/dock.yaml", "valid": True},
            {"path": "system/module.yaml", "valid": True},
            {"path": "system/preferences.yaml", "valid": True},
        ],
    }


def test_validate_unrecognized_schema_message(tree, run):
    tree("m/c.yaml", 'version: "1"\nschema: "bogus"\n')
    r = run("validate", tree.base)
    assert r.code == 1
    assert "schema: unrecognized schema 'bogus'" in errs(r.out_json()["files"][0])


def test_validate_bad_value_type(tree, run):
    tree("p/prefs.json", prefs_cfg(pref("a"), pref("b", value_type="list")))
    r = run("validate", tree.base)
    assert r.code == 1
    f = r.out_json()["files"][0]
    assert f["valid"] is False
    assert (
        "preferences[1].value_type: must be 'bool', 'int', 'string', or 'float', got 'list'"
        in errs(f)
    )


@pytest.mark.parametrize("vt,val", [("bool", True), ("int", 3), ("string", "x"), ("float", 1.5)])
def test_validate_value_types_ok(tree, run, vt, val):
    tree("p/prefs.json", prefs_cfg(pref("a", value_type=vt, value=val)))
    assert ok(run("validate", tree.base))["valid"] is True


def test_validate_unknown_min_version(tree, run):
    tree("p/prefs.json", prefs_cfg(pref("a", min_version="leopard")))
    r = run("validate", tree.base)
    assert r.code == 1
    assert "preferences[0].min_version: unknown version 'leopard'" in errs(
        r.out_json()["files"][0]
    )


def test_validate_unknown_max_version(tree, run):
    tree("p/prefs.json", prefs_cfg(pref("a"), pref("b"), pref("c", max_version="tiger")))
    r = run("validate", tree.base)
    assert r.code == 1
    assert "preferences[2].max_version: unknown version 'tiger'" in errs(
        r.out_json()["files"][0]
    )


def test_validate_min_later_than_max(tree, run):
    tree("p/prefs.json", prefs_cfg(pref("a", min_version="sonoma", max_version="catalina")))
    r = run("validate", tree.base)
    assert r.code == 1
    assert "preferences[0]: min_version 'sonoma' is later than max_version 'catalina'" in errs(
        r.out_json()["files"][0]
    )


def test_validate_min_equals_max_ok(tree, run):
    tree("p/prefs.json", prefs_cfg(pref("a", min_version="sierra", max_version="sierra")))
    assert ok(run("validate", tree.base))["valid"] is True


@pytest.mark.parametrize("missing", ["name", "domain", "key", "value", "value_type", "apply_command"])
def test_validate_preference_missing_required(tree, run, missing):
    p = pref("a")
    del p[missing]
    tree("p/prefs.json", prefs_cfg(p))
    r = run("validate", tree.base)
    assert r.code == 1
    f = r.out_json()["files"][0]
    assert f["valid"] is False and f["errors"]


def test_validate_preference_optional_fields_ok(tree, run):
    tree(
        "p/prefs.json",
        prefs_cfg(
            pref(
                "a",
                check_command="defaults read com.apple.dock k-a",
                expected_state="0",
                min_version="yosemite",
                max_version="sonoma",
                enabled=True,
            )
        ),
    )
    assert ok(run("validate", tree.base))["valid"] is True


@pytest.mark.parametrize("os_name", [None, "linux"])
def test_validate_dock_os_required_macos(tree, run, os_name):
    tree("d/dock.json", dock_cfg(os_name=os_name))
    r = run("validate", tree.base)
    assert r.code == 1
    assert "dock: 'os' is required and must be 'macos'" in errs(r.out_json()["files"][0])


@pytest.mark.parametrize("items", [[], ["Safari", 3], "Safari", None])
def test_validate_dock_items_invalid(tree, run, items):
    d = dock_cfg()
    if items is None:
        del d["items"]
    else:
        d["items"] = items
    tree("d/dock.json", d)
    r = run("validate", tree.base)
    assert r.code == 1
    f = r.out_json()["files"][0]
    assert f["valid"] is False and f["errors"]


def test_validate_multiple_dock_schemas(tree, run):
    tree("a/dock.json", dock_cfg())
    tree("b/dock.json", dock_cfg())
    tree("c/m.yaml", 'version: "1"\nschema: "module"\n')
    r = run("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    files = files_by_path(out)
    msg = "multiple 'dock' schemas found — only one is allowed"
    assert any(msg in errs(files[p]) for p in ("a/dock.json", "b/dock.json"))
    assert files["c/m.yaml"] == {"path": "c/m.yaml", "valid": True}


def test_plan_multiple_docks_fails_even_with_filters(tree, run):
    tree("a/dock.json", dock_cfg())
    tree("b/dock.json", dock_cfg())
    tree("c/m.yaml", 'version: "1"\nschema: "module"\n')
    v = run("validate", tree.base)
    p = run("plan", tree.base, "--os", "linux", "--module", "c")
    assert p.code == 1
    err = p.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == v.out_json()


def test_plan_invalid_pref_fails_even_if_filtered(tree, run):
    tree("p/prefs.json", prefs_cfg(pref("a", value_type="nope")))
    tree("c/m.yaml", 'version: "1"\nschema: "module"\n')
    p = run("plan", tree.base, "--module", "c", "--os-version", "sonoma")
    assert p.code == 1
    assert p.err_json()["error"] == "validation_failed"


# ---------------------------------------------------------------- plan: prefs/dock


def test_plan_spec_example(tree, run):
    tree("system/module.yaml", SYSTEM_MODULE)
    tree("system/preferences.yaml", SYSTEM_PREFS)
    out = ok(run("plan", tree.base, "--os", "macos", "--os-version", "catalina"))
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


def test_plan_preference_full_fields(tree, run):
    p = {
        "name": "Disable dock auto-rearranging",
        "domain": "com.apple.dock",
        "key": "mru-spaces",
        "value": False,
        "value_type": "bool",
        "check_command": "defaults read com.apple.dock mru-spaces",
        "expected_state": "0",
        "apply_command": "defaults write com.apple.dock mru-spaces -bool false",
        "min_version": "mojave",
        "max_version": "ventura",
        "enabled": True,
    }
    tree("prefs/p.json", prefs_cfg(p))
    out = ok(run("plan", tree.base))
    assert out == {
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


def test_plan_preference_check_without_expected(tree, run):
    tree("p/p.json", prefs_cfg(pref("a", check_command="defaults read x")))
    a = ok(run("plan", tree.base))["modules"][0]["actions"][0]
    assert a["check_command"] == "defaults read x"
    assert "expected_state" not in a


def test_plan_preference_values_preserved(tree, run):
    tree(
        "p/p.yaml",
        'version: "1"\nschema: "preferences"\npreferences:\n'
        '  - {name: a, domain: d, key: k1, value: 42, value_type: int, apply_command: c1}\n'
        '  - {name: b, domain: d, key: k2, value: 0.5, value_type: float, apply_command: c2}\n'
        '  - {name: c, domain: d, key: k3, value: "YES", value_type: string, apply_command: c3}\n'
        '  - {name: d, domain: d, key: k4, value: true, value_type: bool, apply_command: c4}\n',
    )
    acts = ok(run("plan", tree.base))["modules"][0]["actions"]
    assert [(a["name"], a["value"], a["value_type"]) for a in acts] == [
        ("a", 42, "int"),
        ("b", 0.5, "float"),
        ("c", "YES", "string"),
        ("d", True, "bool"),
    ]
    assert all(a["type"] == "set_preference" for a in acts)
    assert isinstance(acts[0]["value"], int) and not isinstance(acts[0]["value"], bool)
    assert acts[3]["value"] is True


def test_plan_preferences_config_order_and_disabled(tree, run):
    tree(
        "p/p.json",
        prefs_cfg(pref("zeta"), pref("alpha", enabled=False), pref("mid"), pref("beta", enabled=True)),
    )
    acts = ok(run("plan", tree.base))["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["zeta", "mid", "beta"]


def _version_tree(tree):
    tree(
        "p/p.json",
        prefs_cfg(
            pref("range", min_version="mojave", max_version="ventura"),
            pref("from_sierra", min_version="sierra"),
            pref("until_catalina", max_version="catalina"),
            pref("any"),
            pref("off", enabled=False),
        ),
    )


@pytest.mark.parametrize(
    "version,expected",
    [
        ("yosemite", ["until_catalina", "any"]),
        ("sierra", ["from_sierra", "until_catalina", "any"]),
        ("mojave", ["range", "from_sierra", "until_catalina", "any"]),
        ("catalina", ["range", "from_sierra", "until_catalina", "any"]),
        ("big_sur", ["range", "from_sierra", "any"]),
        ("ventura", ["range", "from_sierra", "any"]),
        ("sonoma", ["from_sierra", "any"]),
    ],
)
def test_plan_os_version_filter(tree, run, version, expected):
    _version_tree(tree)
    acts = ok(run("plan", tree.base, "--os-version", version))["modules"][0]["actions"]
    assert [a["name"] for a in acts] == expected


def test_plan_no_os_version_includes_all_enabled(tree, run):
    _version_tree(tree)
    acts = ok(run("plan", tree.base))["modules"][0]["actions"]
    assert [a["name"] for a in acts] == ["range", "from_sierra", "until_catalina", "any"]


def test_plan_os_version_filters_all_module_remains(tree, run):
    tree("p/p.json", prefs_cfg(pref("a", min_version="sonoma")))
    tree("z/m.yaml", 'version: "1"\nschema: "module"\n')
    out = ok(run("plan", tree.base, "--os-version", "mojave"))
    assert out == {"modules": [{"name": "p", "actions": []}, {"name": "z", "actions": []}]}


def test_plan_all_disabled_module_still_listed(tree, run):
    tree("p/p.json", prefs_cfg(pref("a", enabled=False)))
    out = ok(run("plan", tree.base))
    assert out == {"modules": [{"name": "p", "actions": []}]}


def test_plan_unknown_os_version(tree, run):
    tree("p/p.json", prefs_cfg(pref("a")))
    r = run("plan", tree.base, "--os-version", "leopard")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "unknown_os_version", "details": "unknown version 'leopard'"}


def test_plan_dock_action(tree, run):
    items = ["Launchpad", "Safari", "Firefox", "iTerm", "System Preferences"]
    tree(
        "desk/dock.yaml",
        'version: "1"\nschema: "dock"\n\nos: macos\n\nitems:\n'
        + "".join("  - %s\n" % i for i in items),
    )
    out = ok(run("plan", tree.base))
    assert out == {
        "modules": [{"name": "desk", "actions": [{"type": "configure_dock", "items": items}]}]
    }


def test_plan_dock_os_filter(tree, run):
    tree("desk/dock.json", dock_cfg(items=["Zed", "Alpha"]))
    tree("other/m.yaml", 'version: "1"\nschema: "module"\n')
    mac = ok(run("plan", tree.base, "--os", "macos"))
    assert mod(mac, "desk")["actions"] == [{"type": "configure_dock", "items": ["Zed", "Alpha"]}]
    lin = ok(run("plan", tree.base, "--os", "linux"))
    assert lin == {"modules": [{"name": "other", "actions": []}]}


def test_plan_dock_module_filter(tree, run):
    tree("desk/dock.json", dock_cfg())
    tree("other/m.yaml", 'version: "1"\nschema: "module"\n')
    assert ok(run("plan", tree.base, "--module", "other")) == {
        "modules": [{"name": "other", "actions": []}]
    }
    out = ok(run("plan", tree.base, "--module", "desk"))
    assert [m["name"] for m in out["modules"]] == ["desk"]


def test_plan_preferences_module_filter(tree, run):
    tree("p/p.json", prefs_cfg(pref("a")))
    tree("q/m.yaml", 'version: "1"\nschema: "module"\n')
    out = ok(run("plan", tree.base, "--module", "q"))
    assert out == {"modules": [{"name": "q", "actions": []}]}


def test_plan_full_action_ordering(tree, run, home):
    tree(
        "system/module.yaml",
        'version: "1"\nschema: "module"\nos:\n  name: macos\n  package_manager: brew\n'
        "  packages: [zsh, dockutil]\n  applications: [slack, alacritty]\n"
        "actions:\n  - type: link\n    source: gitconfig\n    destination: ~/.gitconfig\n"
        "  - type: run\n    source: setup.sh\n",
    )
    tree("system/gitconfig", "")
    tree("system/setup.sh", "")
    tree("system/prefs.json", prefs_cfg(pref("second-alpha"), pref("first-zeta")))
    tree("system/dock.json", dock_cfg(items=["Safari", "Firefox"]))
    out = ok(run("plan", tree.base, "--os", "macos", "--os-version", "sonoma"))
    assert [m["name"] for m in out["modules"]] == ["system"]
    acts = out["modules"][0]["actions"]
    summary = [
        (a["type"], a.get("package") or a.get("application") or a.get("name") or a.get("destination"))
        for a in acts
    ]
    assert summary[:4] == [
        ("install_package", "dockutil"),
        ("install_package", "zsh"),
        ("install_application", "alacritty"),
        ("install_application", "slack"),
    ]
    assert [a["type"] for a in acts[4:]] == [
        "link",
        "run",
        "set_preference",
        "set_preference",
        "configure_dock",
    ]
    assert acts[4]["destination"] == str(home / ".gitconfig")
    assert [a["name"] for a in acts[6:8]] == ["second-alpha", "first-zeta"]
    assert acts[8] == {"type": "configure_dock", "items": ["Safari", "Firefox"]}


def test_plan_module_with_prefs_merged_single_entry(tree, run):
    tree("a/module.yaml", 'version: "1"\nschema: "module"\n')
    tree("a/prefs.yaml", json.dumps(prefs_cfg(pref("x"))))
    tree("b/prefs.yaml", json.dumps(prefs_cfg(pref("y"))))
    out = ok(run("plan", tree.base))
    assert [m["name"] for m in out["modules"]] == ["a", "b"]
    assert [a["name"] for a in mod(out, "a")["actions"]] == ["x"]
    assert [a["name"] for a in mod(out, "b")["actions"]] == ["y"]


# ---------------------------------------------------------------- conflicts


def test_conflict_across_modules(tree, run, home):
    tree(
        "git/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        "  - type: link\n    source: gitconfig\n    destination: ~/.gitconfig\n",
    )
    tree("git/gitconfig", "")
    tree(
        "tools/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        "  - type: copy\n    source: gitconfig\n    destination: %s\n" % (home / ".gitconfig"),
    )
    tree("tools/gitconfig", "")
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "conflict"
    assert len(err["conflicts"]) == 1
    c = err["conflicts"][0]
    assert c["destination"] == str(home / ".gitconfig")
    srcs = c["sources"]
    assert [(s["module"], s["type"]) for s in srcs] == [("git", "link"), ("tools", "copy")]
    assert rp(srcs[0]["source"]) == rp(tree.base / "git" / "gitconfig")
    assert rp(srcs[1]["source"]) == rp(tree.base / "tools" / "gitconfig")
    assert all(set(s) == {"module", "type", "source"} for s in srcs)


def test_conflict_within_module_and_sorting(tree, run, home):
    # module "m": wildcard copy + explicit link resolve to same destinations
    tree(
        "m/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        '  - type: copy\n    source: "*"\n    destination: /etc/app/\n'
        "  - type: link\n    source: b.conf\n    destination: /etc/app/a.conf\n"
        "  - type: link\n    source: zz.conf\n    destination: ~/zz\n"
        "  - type: copy\n    source: other.conf\n    destination: ~/zz\n",
    )
    tree("m/a.conf", "")
    tree("m/b.conf", "")
    tree("m/zz.conf", "")
    tree("m/other.conf", "")
    r = run("plan", tree.base)
    assert r.code == 1, r.stdout
    err = r.err_json()
    assert err["error"] == "conflict"
    dests = [c["destination"] for c in err["conflicts"]]
    assert dests == sorted([str(home / "zz"), "/etc/app/a.conf"])
    by = {c["destination"]: c["sources"] for c in err["conflicts"]}
    a = by["/etc/app/a.conf"]
    assert [rp(s["source"]) for s in a] == [rp(tree.base / "m" / "a.conf"), rp(tree.base / "m" / "b.conf")]
    assert [s["type"] for s in a] == ["copy", "link"]
    assert all(s["module"] == "m" for s in a)
    z = by[str(home / "zz")]
    assert [rp(s["source"]) for s in z] == [
        rp(tree.base / "m" / "other.conf"),
        rp(tree.base / "m" / "zz.conf"),
    ]
    assert [s["type"] for s in z] == ["copy", "link"]


def test_conflict_sources_sorted_by_module(tree, run):
    for m in ("zeta", "alpha", "mid"):
        tree(
            "%s/c.yaml" % m,
            'version: "1"\nschema: "module"\nactions:\n'
            "  - type: copy\n    source: f\n    destination: /opt/shared\n",
        )
        tree("%s/f" % m, "")
    r = run("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert [c["destination"] for c in err["conflicts"]] == ["/opt/shared"]
    assert [s["module"] for s in err["conflicts"][0]["sources"]] == ["alpha", "mid", "zeta"]


def test_conflict_hidden_resolution(tree, run, home):
    tree(
        "a/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        "  - type: link\n    source: vimrc\n    destination: ~/vimrc\n    hidden: true\n",
    )
    tree("a/vimrc", "")
    tree(
        "b/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        "  - type: link\n    source: vimrc\n    destination: ~/.vimrc\n",
    )
    tree("b/vimrc", "")
    r = run("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert [c["destination"] for c in err["conflicts"]] == [str(home / ".vimrc")]


def test_no_conflict_for_run_actions(tree, run):
    tree(
        "a/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        "  - type: run\n    source: s.sh\n  - type: run\n    source: s.sh\n"
        "  - type: copy\n    source: s.sh\n    destination: /opt/s.sh\n",
    )
    tree("a/s.sh", "")
    tree("b/p.json", prefs_cfg(pref("same"), pref("same")))
    tree(
        "c/c.yaml",
        'version: "1"\nschema: "module"\nos:\n  name: macos\n  package_manager: brew\n  packages: [git]\n',
    )
    tree(
        "d/c.yaml",
        'version: "1"\nschema: "module"\nos:\n  name: macos\n  package_manager: brew\n  packages: [git]\n',
    )
    out = ok(run("plan", tree.base))
    assert [m["name"] for m in out["modules"]] == ["a", "b", "c", "d"]


def test_conflict_avoided_by_module_filter(tree, run):
    for m in ("a", "b"):
        tree(
            "%s/c.yaml" % m,
            'version: "1"\nschema: "module"\nactions:\n'
            "  - type: copy\n    source: f\n    destination: /opt/shared\n",
        )
        tree("%s/f" % m, "")
    assert run("plan", tree.base).code == 1
    out = ok(run("plan", tree.base, "--module", "a"))
    assert [m["name"] for m in out["modules"]] == ["a"]


def test_conflict_avoided_by_os_filter(tree, run):
    tree(
        "a/c.yaml",
        'version: "1"\nschema: "module"\nos:\n  name: macos\nactions:\n'
        "  - type: copy\n    source: f\n    destination: /opt/shared\n",
    )
    tree("a/f", "")
    tree(
        "b/c.yaml",
        'version: "1"\nschema: "module"\nos:\n  name: linux\nactions:\n'
        "  - type: link\n    source: f\n    destination: /opt/shared\n",
    )
    tree("b/f", "")
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"
    out = ok(run("plan", tree.base, "--os", "linux"))
    assert [m["name"] for m in out["modules"]] == ["b"]


def test_validation_precedes_conflict(tree, run):
    for m in ("a", "b"):
        tree(
            "%s/c.yaml" % m,
            'version: "1"\nschema: "module"\nactions:\n'
            "  - type: copy\n    source: f\n    destination: /opt/shared\n",
        )
        tree("%s/f" % m, "")
    tree("c/p.json", prefs_cfg(pref("x", value_type="bad")))
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"
