import json

from helpers import FAKE_HOME, run_rig


def plan(tree, *extra):
    return run_rig("plan", tree.root, *extra)


def ok_plan(tree, *extra):
    r = plan(tree, *extra)
    assert r.code == 0, r.stderr
    return r.out_json()


def names(p):
    return [m["name"] for m in p["modules"]]


def test_full_plan_example(tree):
    tree.write("git/gitconfig", "x")
    tree.write("git/logo.png", "x")
    tree.write("git/setup.sh", "x")
    tree.mod(
        "git/config.yaml",
        os={
            "name": "macos",
            "package_manager": "brew",
            "packages": ["coreutils"],
            "applications": ["firefox"],
        },
        actions=[
            {"type": "link", "source": "gitconfig", "destination": "~/.gitconfig"},
            {"type": "copy", "source": "logo.png", "destination": "~/config/logo.png"},
            {"type": "run", "source": "setup.sh", "elevated": True},
        ],
    )
    p = ok_plan(tree)
    assert p == {
        "modules": [
            {
                "name": "git",
                "actions": [
                    {"type": "install_package", "manager": "brew", "package": "coreutils"},
                    {"type": "install_application", "manager": "brew", "application": "firefox"},
                    {"type": "link", "source": tree.abs("git/gitconfig"),
                     "destination": f"{FAKE_HOME}/.gitconfig", "elevated": False},
                    {"type": "copy", "source": tree.abs("git/logo.png"),
                     "destination": f"{FAKE_HOME}/config/logo.png", "elevated": False},
                    {"type": "run", "source": tree.abs("git/setup.sh"), "elevated": True},
                ],
            }
        ]
    }


def test_yaml_text_module(tree):
    tree.write("vim/vimrc", "x")
    tree.write(
        "vim/rig.yml",
        'version: "1"\nschema: module\nactions:\n'
        "  - type: link\n    source: vimrc\n    destination: ~/.vimrc\n",
    )
    p = ok_plan(tree)
    assert p == {"modules": [{"name": "vim", "actions": [
        {"type": "link", "source": tree.abs("vim/vimrc"),
         "destination": f"{FAKE_HOME}/.vimrc", "elevated": False}]}]}


def test_package_and_application_sorting(tree):
    tree.mod(
        "m/c.json",
        os={
            "name": "linux",
            "package_manager": "apt",
            "packages": ["zsh", "curl", "make"],
            "applications": ["vlc", "chromium"],
        },
    )
    p = ok_plan(tree)
    acts = p["modules"][0]["actions"]
    assert acts == [
        {"type": "install_package", "manager": "apt", "package": "curl"},
        {"type": "install_package", "manager": "apt", "package": "make"},
        {"type": "install_package", "manager": "apt", "package": "zsh"},
        {"type": "install_application", "manager": "apt", "application": "chromium"},
        {"type": "install_application", "manager": "apt", "application": "vlc"},
    ]


def test_file_actions_keep_config_order(tree):
    for f in ["c", "a", "b"]:
        tree.write(f"m/{f}", "x")
    tree.mod(
        "m/c.json",
        actions=[
            {"type": "run", "source": "c"},
            {"type": "copy", "source": "a", "destination": "/opt/a"},
            {"type": "link", "source": "b", "destination": "/opt/b"},
        ],
        os={"name": "linux", "package_manager": "yum", "packages": ["p"]},
    )
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["install_package", "run", "copy", "link"]
    assert [a.get("source") for a in acts[1:]] == [tree.abs("m/c"), tree.abs("m/a"), tree.abs("m/b")]


def test_modules_sorted_and_nested_names(tree):
    tree.mod("zsh/c.json")
    tree.mod("tools/vim/c.json")
    tree.mod("alpha/c.yaml")
    p = ok_plan(tree)
    assert names(p) == ["alpha", "tools/vim", "zsh"]
    for m in p["modules"]:
        assert m["actions"] == []


def test_root_level_config_not_a_module(tree):
    tree.mod("root.yaml")
    tree.mod("git/c.json")
    p = ok_plan(tree)
    assert names(p) == ["git"]


def test_run_omits_destination(tree):
    tree.write("m/s.sh", "x")
    tree.mod("m/c.json", actions=[{"type": "run", "source": "s.sh", "destination": "~/s.sh"}])
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert acts == [{"type": "run", "source": tree.abs("m/s.sh"), "elevated": False}]


def test_absolute_destination_kept(tree):
    tree.write("m/f", "x")
    tree.mod("m/c.json", actions=[{"type": "copy", "source": "f", "destination": "/etc/f.conf",
                                    "elevated": True}])
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert acts == [{"type": "copy", "source": tree.abs("m/f"), "destination": "/etc/f.conf",
                     "elevated": True}]


def test_home_env_used(tree):
    tree.write("m/f", "x")
    tree.mod("m/c.json", actions=[{"type": "link", "source": "f", "destination": "~/x/f"}])
    r = run_rig("plan", tree.root, home="/Users/someone")
    assert r.code == 0, r.stderr
    assert r.out_json()["modules"][0]["actions"][0]["destination"] == "/Users/someone/x/f"


def test_source_in_subdirectory(tree):
    tree.write("m/sub/f.txt", "x")
    tree.mod("m/c.json", actions=[{"type": "copy", "source": "sub/f.txt", "destination": "~/f.txt"}])
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert acts[0]["source"] == tree.abs("m/sub/f.txt")


def test_hidden_prefixes_dot(tree):
    tree.write("m/bashrc", "x")
    tree.write("m/.profile", "x")
    tree.mod(
        "m/c.json",
        actions=[
            {"type": "link", "source": "bashrc", "destination": "~/bashrc", "hidden": True},
            {"type": "link", "source": ".profile", "destination": "~/.profile", "hidden": True},
            {"type": "copy", "source": "bashrc", "destination": "/opt/cfg/bashrc", "hidden": False},
        ],
    )
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert [a["destination"] for a in acts] == [
        f"{FAKE_HOME}/.bashrc",
        f"{FAKE_HOME}/.profile",
        "/opt/cfg/bashrc",
    ]


def test_hidden_on_nested_destination_only_changes_filename(tree):
    tree.write("m/conf", "x")
    tree.mod("m/c.json", actions=[{"type": "copy", "source": "conf", "destination": "~/app/conf",
                                    "hidden": True}])
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert acts[0]["destination"] == f"{FAKE_HOME}/app/.conf"


def test_wildcard_expansion(tree):
    tree.write("m/zeta.txt", "x")
    tree.write("m/alpha.sh", "x")
    tree.write("m/mid.png", "x")
    tree.write("m/.hidden", "x")
    tree.write("m/other.yml", "x")
    tree.write("m/data.json", {"no": "version"})
    tree.write("m/subdir/inner.txt", "x")
    tree.mod("m/c.yaml", actions=[{"type": "copy", "source": "*", "destination": "~/cfg/"}])
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert acts == [
        {"type": "copy", "source": tree.abs(f"m/{n}"), "destination": f"{FAKE_HOME}/cfg/{n}",
         "elevated": False}
        for n in ["alpha.sh", "mid.png", "zeta.txt"]
    ]


def test_wildcard_with_hidden_and_elevated(tree):
    tree.write("m/b", "x")
    tree.write("m/a", "x")
    tree.mod("m/c.json", actions=[{"type": "link", "source": "*", "destination": "/etc/x/",
                                    "hidden": True, "elevated": True}])
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert acts == [
        {"type": "link", "source": tree.abs("m/a"), "destination": "/etc/x/.a", "elevated": True},
        {"type": "link", "source": tree.abs("m/b"), "destination": "/etc/x/.b", "elevated": True},
    ]


def test_wildcard_zero_matches(tree):
    tree.write("m/.dot", "x")
    tree.mod("m/c.json", actions=[{"type": "copy", "source": "*", "destination": "~/cfg/"}])
    p = ok_plan(tree)
    assert p == {"modules": [{"name": "m", "actions": []}]}


def test_wildcard_interleaved_with_config_order(tree):
    tree.write("m/b.txt", "x")
    tree.write("m/a.txt", "x")
    tree.mod("m/c.json", actions=[
        {"type": "run", "source": "b.txt"},
        {"type": "copy", "source": "*", "destination": "/d/"},
        {"type": "run", "source": "a.txt"},
    ])
    acts = ok_plan(tree)["modules"][0]["actions"]
    assert [(a["type"], a["source"]) for a in acts] == [
        ("run", tree.abs("m/b.txt")),
        ("copy", tree.abs("m/a.txt")),
        ("copy", tree.abs("m/b.txt")),
        ("run", tree.abs("m/a.txt")),
    ]


def _os_tree(tree):
    tree.mod("mac/c.json", os={"name": "macos"})
    tree.mod("lin/c.json", os={"name": "linux"})
    tree.mod("any/c.json")


def test_no_os_flag_includes_all(tree):
    _os_tree(tree)
    assert names(ok_plan(tree)) == ["any", "lin", "mac"]


def test_os_flag_filters(tree):
    _os_tree(tree)
    assert names(ok_plan(tree, "--os", "macos")) == ["any", "mac"]
    assert names(ok_plan(tree, "--os", "linux")) == ["any", "lin"]


def test_module_flag(tree):
    _os_tree(tree)
    assert names(ok_plan(tree, "--module", "lin")) == ["lin"]
    assert names(ok_plan(tree, "--module", "mac", "any", "nope")) == ["any", "mac"]


def test_module_flag_unknown_only(tree):
    _os_tree(tree)
    r = plan(tree, "--module", "nope")
    assert r.code == 0
    assert r.out_json() == {"modules": []}


def test_os_and_module_intersection(tree):
    _os_tree(tree)
    assert names(ok_plan(tree, "--os", "linux", "--module", "lin", "mac")) == ["lin"]
    r = plan(tree, "--os", "linux", "--module", "mac")
    assert r.code == 0
    assert r.out_json() == {"modules": []}


def test_module_flag_nested_name(tree):
    tree.mod("tools/vim/c.json")
    tree.mod("tools/git/c.json")
    assert names(ok_plan(tree, "--module", "tools/vim")) == ["tools/vim"]


def test_plan_validation_failed_matches_validate(tree):
    tree.mod("good/c.json")
    tree.write("bad/c.json", {"version": "3", "schema": "module"})
    tree.write("broken/c.yaml", "{{{{")
    v = run_rig("validate", tree.root)
    assert v.code == 1
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    details = err["details"]
    if isinstance(details, str):
        details = json.loads(details)
    assert details == v.out_json()


def test_plan_file_not_found(tree):
    tree.mod("git/c.json", actions=[{"type": "copy", "source": "missing.txt", "destination": "~/m"}])
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "file_not_found"
    details = err["details"] if isinstance(err["details"], str) else json.dumps(err["details"])
    assert "module 'git'" in details
    assert "missing source file 'missing.txt'" in details


def test_plan_file_not_found_validate_still_ok(tree):
    tree.mod("git/c.json", actions=[{"type": "run", "source": "missing.sh"}])
    v = run_rig("validate", tree.root)
    assert v.code == 0
    assert v.out_json()["valid"] is True


def test_plan_no_configs_empty(tree):
    r = plan(tree)
    assert r.code == 1
    assert r.err_json()["error"] == "no_configs"


def test_plan_no_configs_only_unversioned(tree):
    tree.write("a/x.yaml", "foo: 1\n")
    tree.write("a/y.json", {"a": 1})
    tree.write(".git/c.json", {"version": "1", "schema": "module"})
    r = plan(tree)
    assert r.code == 1
    assert r.err_json()["error"] == "no_configs"


def test_plan_parse_error_only_is_validation_failed(tree):
    tree.write("a/x.json", "{oops")
    r = plan(tree)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_plan_stdout_empty_on_error(tree):
    r = plan(tree)
    assert r.code == 1
    assert r.stdout.strip() == ""


def test_plan_deterministic(tree):
    for n in ["c", "b", "a"]:
        tree.write(f"m{n}/f{n}", "x")
        tree.mod(f"m{n}/c.json", actions=[{"type": "copy", "source": "*", "destination": "~/d/"}])
    r1 = plan(tree)
    r2 = plan(tree)
    assert r1.code == 0
    assert r1.stdout == r2.stdout
