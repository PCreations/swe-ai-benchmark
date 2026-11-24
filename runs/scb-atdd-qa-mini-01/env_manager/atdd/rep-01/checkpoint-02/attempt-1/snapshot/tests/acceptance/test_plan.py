import json

from conftest import write

MOD = 'version: "1"\nschema: "module"\n'


def test_full_plan_example(rig, tree, home):
    write(
        tree,
        "git/config.yaml",
        MOD
        + """os:
  name: macos
  package_manager: brew
  packages:
    - wget
    - coreutils
  applications:
    - slack
    - firefox
actions:
  - type: link
    source: gitconfig
    destination: ~/.gitconfig
  - type: copy
    source: logo.png
    destination: ~/config/logo.png
    hidden: false
  - type: run
    source: setup.sh
    destination: ~/ignored
    elevated: true
""",
    )
    for f in ("gitconfig", "logo.png", "setup.sh"):
        write(tree, f"git/{f}", "x")
    r = rig("plan", tree)
    assert r.code == 0, r.stderr
    m = tree / "git"
    assert r.out_json() == {
        "modules": [
            {
                "name": "git",
                "actions": [
                    {"type": "install_package", "manager": "brew", "package": "coreutils"},
                    {"type": "install_package", "manager": "brew", "package": "wget"},
                    {"type": "install_application", "manager": "brew", "application": "firefox"},
                    {"type": "install_application", "manager": "brew", "application": "slack"},
                    {"type": "link", "source": str(m / "gitconfig"), "destination": f"{home}/.gitconfig", "elevated": False},
                    {"type": "copy", "source": str(m / "logo.png"), "destination": f"{home}/config/logo.png", "elevated": False},
                    {"type": "run", "source": str(m / "setup.sh"), "elevated": True},
                ],
            }
        ]
    }


def test_file_actions_keep_config_order(rig, tree, home):
    write(
        tree,
        "m/config.yaml",
        MOD
        + """actions:
  - type: run
    source: z.sh
  - type: copy
    source: b
    destination: /opt/b
  - type: link
    source: a
    destination: ~/a
""",
    )
    for f in ("z.sh", "a", "b"):
        write(tree, f"m/{f}", "x")
    r = rig("plan", tree)
    assert r.code == 0, r.stderr
    m = tree / "m"
    assert r.out_json()["modules"][0]["actions"] == [
        {"type": "run", "source": str(m / "z.sh"), "elevated": False},
        {"type": "copy", "source": str(m / "b"), "destination": "/opt/b", "elevated": False},
        {"type": "link", "source": str(m / "a"), "destination": f"{home}/a", "elevated": False},
    ]


def test_modules_sorted_nested_names_and_root_not_module(rig, tree):
    write(tree, "zsh/config.yaml", MOD)
    write(tree, "apps/vim/config.yaml", MOD)
    write(tree, "bash/config.json", json.dumps({"version": "1", "schema": "module"}))
    write(tree, "root.yaml", MOD)
    r = rig("plan", tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "modules": [
            {"name": "apps/vim", "actions": []},
            {"name": "bash", "actions": []},
            {"name": "zsh", "actions": []},
        ]
    }


def test_hidden_modifier(rig, tree, home):
    write(
        tree,
        "m/config.yaml",
        MOD
        + """actions:
  - type: link
    source: gitconfig
    destination: ~/conf/gitconfig
    hidden: true
  - type: link
    source: gitconfig
    destination: ~/.gitconfig
    hidden: true
""",
    )
    write(tree, "m/gitconfig", "x")
    r = rig("plan", tree)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["destination"] for a in acts] == [
        f"{home}/conf/.gitconfig",
        f"{home}/.gitconfig",
    ]


def test_wildcard_expansion(rig, tree, home):
    write(
        tree,
        "dots/config.yaml",
        MOD
        + """actions:
  - type: copy
    source: "*"
    destination: ~/cfg/
    elevated: true
""",
    )
    write(tree, "dots/zeta.txt", "x")
    write(tree, "dots/alpha.sh", "x")
    write(tree, "dots/.hidden", "x")
    write(tree, "dots/extra.json", "{}")
    write(tree, "dots/extra.yml", "a: 1\n")
    write(tree, "dots/sub/inner.txt", "x")
    r = rig("plan", tree)
    assert r.code == 0, r.stderr
    m = tree / "dots"
    assert r.out_json() == {
        "modules": [
            {
                "name": "dots",
                "actions": [
                    {"type": "copy", "source": str(m / "alpha.sh"), "destination": f"{home}/cfg/alpha.sh", "elevated": True},
                    {"type": "copy", "source": str(m / "zeta.txt"), "destination": f"{home}/cfg/zeta.txt", "elevated": True},
                ],
            }
        ]
    }


def test_wildcard_hidden(rig, tree, home):
    write(
        tree,
        "dots/config.yaml",
        MOD + 'actions:\n  - type: link\n    source: "*"\n    destination: /etc/x/\n    hidden: true\n',
    )
    write(tree, "dots/bashrc", "x")
    r = rig("plan", tree)
    assert r.code == 0, r.stderr
    m = tree / "dots"
    assert r.out_json()["modules"][0]["actions"] == [
        {"type": "link", "source": str(m / "bashrc"), "destination": "/etc/x/.bashrc", "elevated": False}
    ]


def test_wildcard_zero_matches(rig, tree):
    write(
        tree,
        "dots/config.yaml",
        MOD + 'actions:\n  - type: copy\n    source: "*"\n    destination: ~/cfg/\n',
    )
    r = rig("plan", tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "dots", "actions": []}]}


def test_file_not_found(rig, tree):
    write(
        tree,
        "git/config.yaml",
        MOD + "actions:\n  - type: link\n    source: missing.txt\n    destination: ~/m\n",
    )
    r = rig("plan", tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "file_not_found"
    details = json.dumps(err["details"]) if not isinstance(err["details"], str) else err["details"]
    assert "module 'git'" in details
    assert "missing source file 'missing.txt'" in details


def test_validation_failed_matches_validate(rig, tree):
    write(tree, "git/config.yaml", 'version: 1\n')
    write(tree, "ok/config.yaml", MOD)
    write(tree, "bad/x.json", '{"version": ')
    v = rig("validate", tree)
    assert v.code == 1
    r = rig("plan", tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == v.out_json()


def test_parse_error_only_is_validation_failed(rig, tree):
    write(tree, "x/broken.yaml", "a: [\n")
    r = rig("plan", tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == rig("validate", tree).out_json()


def test_no_configs_empty(rig, tree):
    r = rig("plan", tree)
    assert r.code == 1
    assert r.err_json()["error"] == "no_configs"
    assert "details" in r.err_json()


def test_no_configs_only_unversioned(rig, tree):
    write(tree, "a/x.yaml", "foo: 1\n")
    write(tree, "b/y.json", '{"schema": "module"}')
    write(tree, "c/readme.md", "hi")
    r = rig("plan", tree)
    assert r.code == 1
    assert r.err_json()["error"] == "no_configs"


def _os_tree(tree):
    write(tree, "mac/config.yaml", MOD + "os:\n  name: macos\n")
    write(tree, "lin/config.yaml", MOD + "os:\n  name: linux\n")
    write(tree, "any/config.yaml", MOD)


def names(r):
    assert r.code == 0, r.stderr
    return [m["name"] for m in r.out_json()["modules"]]


def test_no_filter_includes_all(rig, tree):
    _os_tree(tree)
    assert names(rig("plan", tree)) == ["any", "lin", "mac"]


def test_os_filter(rig, tree):
    _os_tree(tree)
    assert names(rig("plan", tree, "--os", "linux")) == ["any", "lin"]
    assert names(rig("plan", tree, "--os", "macos")) == ["any", "mac"]


def test_module_filter_multiple_and_unknown(rig, tree):
    _os_tree(tree)
    assert names(rig("plan", tree, "--module", "mac", "nope", "any")) == ["any", "mac"]


def test_module_and_os_intersection(rig, tree):
    _os_tree(tree)
    assert names(rig("plan", tree, "--os", "linux", "--module", "mac", "lin")) == ["lin"]


def test_filters_exclude_all(rig, tree):
    _os_tree(tree)
    r = rig("plan", tree, "--os", "linux", "--module", "mac")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}
    r = rig("plan", tree, "--module", "nope")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}
