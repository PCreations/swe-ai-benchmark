import json
import os

GOOD = 'version: "1"\nschema: "module"\n'


def rp(p):
    return os.path.realpath(str(p))


def norm(plan):
    """Realpath-normalize source/destination for comparison (tmp dirs may be symlinked)."""
    for m in plan["modules"]:
        for a in m["actions"]:
            for k in ("source", "destination"):
                if k in a:
                    assert os.path.isabs(a[k]), a
                    a[k] = rp(a[k])
    return plan


def test_plan_full_example(rig, tree, home):
    b = tree.base
    tree("git/gitconfig", "x")
    tree("git/logo.png", "x")
    tree("git/setup.sh", "x")
    tree(
        "git/config.yaml",
        GOOD
        + "os:\n  name: macos\n  package_manager: brew\n  packages: [zlib, coreutils]\n"
        + "  applications: [zoom, firefox]\n"
        + "actions:\n"
        + "  - type: link\n    source: gitconfig\n    destination: ~/.gitconfig\n"
        + "  - type: copy\n    source: logo.png\n    destination: ~/config/logo.png\n"
        + "  - type: run\n    source: setup.sh\n    destination: ~/ignored\n    elevated: true\n",
    )
    r = rig("plan", b)
    assert r.code == 0, r.stderr
    plan = norm(r.out_json())
    g = rp(b / "git")
    h = rp(home)
    assert plan == {
        "modules": [
            {
                "name": "git",
                "actions": [
                    {"type": "install_package", "manager": "brew", "package": "coreutils"},
                    {"type": "install_package", "manager": "brew", "package": "zlib"},
                    {"type": "install_application", "manager": "brew", "application": "firefox"},
                    {"type": "install_application", "manager": "brew", "application": "zoom"},
                    {"type": "link", "source": g + "/gitconfig", "destination": h + "/.gitconfig", "elevated": False},
                    {"type": "copy", "source": g + "/logo.png", "destination": h + "/config/logo.png", "elevated": False},
                    {"type": "run", "source": g + "/setup.sh", "elevated": True},
                ],
            }
        ]
    }


def test_plan_modules_sorted_nested_names_and_root_excluded(rig, tree):
    tree("root.yaml", GOOD)
    tree("zsh/c.yaml", GOOD)
    tree("tools/vim/c.yaml", GOOD)
    tree("alpha/c.json", json.dumps({"version": "1", "schema": "module"}))
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["alpha", "tools/vim", "zsh"]
    assert all(m["actions"] == [] for m in r.out_json()["modules"])


def test_plan_file_actions_config_order(rig, tree, home):
    for n in ("b", "a", "c"):
        tree(f"m/{n}", "x")
    tree(
        "m/c.yaml",
        GOOD
        + "actions:\n"
        + "  - type: run\n    source: b\n"
        + "  - type: copy\n    source: a\n    destination: /opt/a\n"
        + "  - type: link\n    source: c\n    destination: ~/c\n",
    )
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    acts = norm(r.out_json())["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["run", "copy", "link"]
    assert acts[1]["destination"] == rp("/opt/a")


def test_plan_wildcard_expansion(rig, tree, home):
    tree("m/zeta.txt", "x")
    tree("m/alpha.sh", "x")
    tree("m/.hidden", "x")
    tree("m/other.json", "{}")
    tree("m/other.yml", "a: 1")
    tree("m/sub/inner.txt", "x")
    tree("m/c.yaml", GOOD + "actions:\n  - type: copy\n    source: \"*\"\n    destination: ~/dots/\n")
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    acts = norm(r.out_json())["modules"][0]["actions"]
    m = rp(tree.base / "m")
    h = rp(home)
    assert acts == [
        {"type": "copy", "source": m + "/alpha.sh", "destination": h + "/dots/alpha.sh", "elevated": False},
        {"type": "copy", "source": m + "/zeta.txt", "destination": h + "/dots/zeta.txt", "elevated": False},
    ]


def test_plan_wildcard_hidden_elevated(rig, tree, home):
    tree("m/bashrc", "x")
    tree("m/c.yaml", GOOD + "actions:\n  - type: link\n    source: \"*\"\n    destination: ~/\n    hidden: true\n    elevated: true\n")
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    acts = norm(r.out_json())["modules"][0]["actions"]
    assert acts == [
        {"type": "link", "source": rp(tree.base / "m") + "/bashrc", "destination": rp(home) + "/.bashrc", "elevated": True}
    ]


def test_plan_wildcard_zero_matches(rig, tree):
    tree("m/c.yaml", GOOD + "actions:\n  - type: copy\n    source: \"*\"\n    destination: ~/d/\n")
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "m", "actions": []}]}


def test_plan_hidden_prefix(rig, tree, home):
    tree("m/vimrc", "x")
    tree(
        "m/c.yaml",
        GOOD
        + "actions:\n"
        + "  - type: link\n    source: vimrc\n    destination: ~/conf/vimrc\n    hidden: true\n"
        + "  - type: link\n    source: vimrc\n    destination: ~/.already\n    hidden: true\n",
    )
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    acts = norm(r.out_json())["modules"][0]["actions"]
    h = rp(home)
    assert acts[0]["destination"] == h + "/conf/.vimrc"
    assert acts[1]["destination"] == h + "/.already"


def test_plan_file_not_found(rig, tree):
    tree("git/c.yaml", GOOD + "actions:\n  - type: link\n    source: missing.txt\n    destination: ~/x\n")
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.stdout.strip() == ""
    e = r.err_json()
    assert e["error"] == "file_not_found"
    assert "module 'git'" in e["details"]
    assert "missing source file 'missing.txt'" in e["details"]


def test_plan_validation_failed_matches_validate(rig, tree):
    tree("git/c.yaml", GOOD)
    tree("bad/c.yaml", 'version: "3"\n')
    tree("broken/c.json", "{oops")
    v = rig("validate", tree.base)
    assert v.code == 1
    p = rig("plan", tree.base)
    assert p.code == 1
    assert p.stdout.strip() == ""
    e = p.err_json()
    assert e["error"] == "validation_failed"
    assert e["details"] == v.out_json()


def test_plan_parse_error_only_is_validation_failed(rig, tree):
    tree("x.yaml", "a: [unclosed\n")
    r = rig("plan", tree.base)
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "validation_failed"
    assert e["details"]["valid"] is False


def test_plan_no_configs(rig, tree):
    tree("notes.yaml", "name: x\n")
    tree("readme.txt", "hi")
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "no_configs"


def test_plan_no_configs_empty_dir(rig, tree):
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "no_configs"


def _os_tree(tree):
    tree("mac/c.yaml", GOOD + "os:\n  name: macos\n")
    tree("lin/c.yaml", GOOD + "os:\n  name: linux\n")
    tree("any/c.yaml", GOOD)


def names(r):
    assert r.code == 0, r.stderr
    return [m["name"] for m in r.out_json()["modules"]]


def test_os_filter(rig, tree):
    _os_tree(tree)
    assert names(rig("plan", tree.base)) == ["any", "lin", "mac"]
    assert names(rig("plan", tree.base, "--os", "macos")) == ["any", "mac"]
    assert names(rig("plan", tree.base, "--os", "linux")) == ["any", "lin"]


def test_module_filter(rig, tree):
    _os_tree(tree)
    assert names(rig("plan", tree.base, "--module", "mac", "lin", "nope")) == ["lin", "mac"]
    assert names(rig("plan", tree.base, "--module", "lin")) == ["lin"]


def test_module_and_os_intersection(rig, tree):
    _os_tree(tree)
    assert names(rig("plan", tree.base, "--os", "macos", "--module", "lin", "any")) == ["any"]


def test_filters_exclude_all(rig, tree):
    _os_tree(tree)
    r = rig("plan", tree.base, "--os", "linux", "--module", "mac")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}
    r = rig("plan", tree.base, "--module", "nope")
    assert r.code == 0
    assert r.out_json() == {"modules": []}


def test_plan_deterministic(rig, tree):
    _os_tree(tree)
    tree("mac/f", "x")
    tree("mac/c.yaml", GOOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [b, a]\n"
         "actions:\n  - type: copy\n    source: \"*\"\n    destination: /tmp/x/\n")
    a = rig("plan", tree.base)
    b = rig("plan", tree.base)
    assert a.code == 0
    assert a.stdout == b.stdout
