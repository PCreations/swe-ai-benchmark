import json

from conftest import run_rig, write


def module(root, name, cfg, files=(), cfg_name="rig.json"):
    d = root / name if name else root
    full = {"version": "1", "schema": "module"}
    full.update(cfg)
    write(d / cfg_name, full)
    for f in files:
        write(d / f, "content")
    return d


def plan_ok(args, home):
    r = run_rig(["plan"] + args, home)
    assert r.code == 0, r.stderr
    return r.out_json()


def test_plan_full_example_ordering(env):
    root, home = env
    d = module(
        root,
        "git",
        {
            "os": {
                "name": "macos",
                "package_manager": "brew",
                "packages": ["zsh", "coreutils", "git"],
                "applications": ["firefox", "alacritty"],
            },
            "actions": [
                {"type": "link", "source": "gitconfig", "destination": "~/.gitconfig"},
                {"type": "copy", "source": "logo.png", "destination": "~/config/logo.png"},
                {"type": "run", "source": "setup.sh", "destination": "~/x", "elevated": True},
            ],
        },
        files=["gitconfig", "logo.png", "setup.sh"],
    )
    data = plan_ok([root], home)
    assert data == {
        "modules": [
            {
                "name": "git",
                "actions": [
                    {"type": "install_package", "manager": "brew", "package": "coreutils"},
                    {"type": "install_package", "manager": "brew", "package": "git"},
                    {"type": "install_package", "manager": "brew", "package": "zsh"},
                    {"type": "install_application", "manager": "brew", "application": "alacritty"},
                    {"type": "install_application", "manager": "brew", "application": "firefox"},
                    {"type": "link", "source": str(d / "gitconfig"), "destination": str(home / ".gitconfig"), "elevated": False},
                    {"type": "copy", "source": str(d / "logo.png"), "destination": str(home / "config" / "logo.png"), "elevated": False},
                    {"type": "run", "source": str(d / "setup.sh"), "elevated": True},
                ],
            }
        ]
    }


def test_plan_file_actions_keep_config_order(env):
    root, home = env
    d = module(
        root,
        "m",
        {
            "actions": [
                {"type": "run", "source": "z.sh"},
                {"type": "copy", "source": "b", "destination": "/opt/b"},
                {"type": "link", "source": "a", "destination": "/opt/a"},
            ]
        },
        files=["z.sh", "a", "b"],
    )
    data = plan_ok([root], home)
    acts = data["modules"][0]["actions"]
    assert acts == [
        {"type": "run", "source": str(d / "z.sh"), "elevated": False},
        {"type": "copy", "source": str(d / "b"), "destination": "/opt/b", "elevated": False},
        {"type": "link", "source": str(d / "a"), "destination": "/opt/a", "elevated": False},
    ]


def test_plan_modules_sorted_nested_names_and_root_excluded(env):
    root, home = env
    module(root, "zsh", {})
    module(root, "tools/vim", {})
    module(root, "alpha", {}, cfg_name="config.yaml")
    module(root, "", {"actions": [{"type": "run", "source": "r.sh"}]}, files=["r.sh"])
    data = plan_ok([root], home)
    assert [m["name"] for m in data["modules"]] == ["alpha", "tools/vim", "zsh"]
    for m in data["modules"]:
        assert m["actions"] == []


def test_plan_yaml_module(env):
    root, home = env
    d = root / "shell"
    write(
        d / "rig.yaml",
        'version: "1"\n'
        'schema: "module"\n'
        "os:\n"
        "  name: linux\n"
        "  package_manager: apt\n"
        "  packages:\n"
        "    - ripgrep\n"
        "    - curl\n"
        "actions:\n"
        "  - type: link\n"
        "    source: bashrc\n"
        "    destination: ~/bashrc\n"
        "    hidden: true\n"
        "    elevated: true\n"
        "  - type: link\n"
        "    source: bashrc\n"
        "    destination: /etc/bashrc\n",
    )
    write(d / "bashrc", "x")
    data = plan_ok([root], home)
    acts = data["modules"][0]["actions"]
    assert acts[0] == {"type": "install_package", "manager": "apt", "package": "curl"}
    assert acts[1] == {"type": "install_package", "manager": "apt", "package": "ripgrep"}
    assert acts[3] == {"type": "link", "source": str(d / "bashrc"), "destination": "/etc/bashrc", "elevated": False}
    assert acts[2] == {"type": "link", "source": str(d / "bashrc"), "destination": str(home / ".bashrc"), "elevated": True}
    assert len(acts) == 4


def test_plan_hidden_modifier(env):
    root, home = env
    d = module(
        root,
        "m",
        {
            "actions": [
                {"type": "link", "source": "vimrc", "destination": "~/vimrc", "hidden": True},
                {"type": "link", "source": "vimrc", "destination": "~/.already", "hidden": True},
                {"type": "copy", "source": "vimrc", "destination": "/etc/conf/vimrc", "hidden": True},
                {"type": "copy", "source": "vimrc", "destination": "~/plain", "hidden": False},
            ]
        },
        files=["vimrc"],
    )
    acts = plan_ok([root], home)["modules"][0]["actions"]
    assert [a["destination"] for a in acts] == [
        str(home / ".vimrc"),
        str(home / ".already"),
        "/etc/conf/.vimrc",
        str(home / "plain"),
    ]


def test_plan_wildcard_expansion(env):
    root, home = env
    d = module(
        root,
        "dots",
        {
            "actions": [
                {"type": "copy", "source": "*", "destination": "~/cfg/", "elevated": True},
                {"type": "run", "source": "zeta.sh"},
            ]
        },
        files=["zeta.sh", "b.txt", "a.conf", ".hidden", "x.yaml", "y.yml", "sub/inner.txt"],
    )
    # Non-versioned (ignored) but parseable JSON; must be excluded from wildcard.
    write(d / "z.json", {"note": "not a rig config"})
    acts = plan_ok([root], home)["modules"][0]["actions"]
    names = ["a.conf", "b.txt", "zeta.sh"]
    expected = [
        {"type": "copy", "source": str(d / n), "destination": str(home / "cfg" / n), "elevated": True}
        for n in names
    ]
    expected.append({"type": "run", "source": str(d / "zeta.sh"), "elevated": False})
    assert acts == expected


def test_plan_wildcard_hidden(env):
    root, home = env
    d = module(
        root,
        "dots",
        {"actions": [{"type": "link", "source": "*", "destination": "/opt/d/", "hidden": True}]},
        files=["bashrc", "zshrc"],
    )
    acts = plan_ok([root], home)["modules"][0]["actions"]
    assert acts == [
        {"type": "link", "source": str(d / "bashrc"), "destination": "/opt/d/.bashrc", "elevated": False},
        {"type": "link", "source": str(d / "zshrc"), "destination": "/opt/d/.zshrc", "elevated": False},
    ]


def test_plan_wildcard_zero_matches(env):
    root, home = env
    module(root, "empty", {"actions": [{"type": "copy", "source": "*", "destination": "~/x/"}]}, files=[".dot"])
    data = plan_ok([root], home)
    assert data == {"modules": [{"name": "empty", "actions": []}]}


def test_plan_missing_source_file(env):
    root, home = env
    module(root, "git", {"actions": [{"type": "link", "source": "missing.txt", "destination": "~/m"}]})
    r = run_rig(["plan", root], home)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "file_not_found"
    details = json.dumps(err["details"])
    assert "module 'git'" in details
    assert "missing source file 'missing.txt'" in details


def test_plan_missing_source_for_run(env):
    root, home = env
    module(root, "tools", {"actions": [{"type": "run", "source": "install.sh"}]})
    r = run_rig(["plan", root], home)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "file_not_found"
    assert "install.sh" in json.dumps(err["details"])


def test_plan_validation_failed_details_match_validate(env):
    root, home = env
    module(root, "good", {})
    module(root, "bad", {"os": {"name": "plan9"}})
    write(root / "broken" / "x.json", "{nope")
    v = run_rig(["validate", root], home)
    assert v.code == 1
    r = run_rig(["plan", root], home)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == v.out_json()


def test_plan_validation_failed_before_file_not_found(env):
    root, home = env
    module(root, "a", {"actions": [{"type": "link", "source": "missing", "destination": "~/m"}]})
    module(root, "b", {"schema": "nope"})
    r = run_rig(["plan", root], home)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_plan_parse_error_only_is_validation_failed(env):
    root, home = env
    write(root / "x" / "broken.yaml", "version: [\n")
    write(root / "notes.yaml", "a: 1\n")
    r = run_rig(["plan", root], home)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"]["valid"] is False


def test_plan_no_configs(env):
    root, home = env
    write(root / "m" / "other.yaml", "foo: bar\n")
    write(root / "m" / "file.txt", "hi")
    r = run_rig(["plan", root], home)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "no_configs"
    assert "details" in err


def test_plan_no_configs_empty_dir(env):
    root, home = env
    r = run_rig(["plan", root], home)
    assert r.code == 1
    assert r.err_json()["error"] == "no_configs"


def _os_tree(root):
    module(root, "mac", {"os": {"name": "macos"}})
    module(root, "lin", {"os": {"name": "linux", "package_manager": "apt", "packages": ["git"]}})
    module(root, "any", {})


def test_plan_os_filter(env):
    root, home = env
    _os_tree(root)
    assert [m["name"] for m in plan_ok([root], home)["modules"]] == ["any", "lin", "mac"]
    assert [m["name"] for m in plan_ok([root, "--os", "linux"], home)["modules"]] == ["any", "lin"]
    assert [m["name"] for m in plan_ok([root, "--os", "macos"], home)["modules"]] == ["any", "mac"]


def test_plan_module_filter(env):
    root, home = env
    _os_tree(root)
    data = plan_ok([root, "--module", "mac", "lin", "unknown"], home)
    assert [m["name"] for m in data["modules"]] == ["lin", "mac"]


def test_plan_module_and_os_intersection(env):
    root, home = env
    _os_tree(root)
    data = plan_ok([root, "--os", "linux", "--module", "mac", "lin"], home)
    assert [m["name"] for m in data["modules"]] == ["lin"]
    assert data["modules"][0]["actions"] == [{"type": "install_package", "manager": "apt", "package": "git"}]


def test_plan_filters_exclude_all(env):
    root, home = env
    _os_tree(root)
    r = run_rig(["plan", root, "--os", "linux", "--module", "mac"], home)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}
    r = run_rig(["plan", root, "--module", "nothing"], home)
    assert r.code == 0
    assert r.out_json() == {"modules": []}


def test_plan_does_not_mutate_home(env):
    root, home = env
    module(
        root,
        "m",
        {"actions": [
            {"type": "link", "source": "a", "destination": "~/a"},
            {"type": "copy", "source": "a", "destination": "~/sub/a"},
        ]},
        files=["a"],
    )
    plan_ok([root], home)
    assert list(home.iterdir()) == []


def test_plan_is_deterministic(env):
    root, home = env
    _os_tree(root)
    module(root, "w", {"actions": [{"type": "copy", "source": "*", "destination": "~/w/"}]}, files=["c", "a", "b"])
    r1 = run_rig(["plan", root], home)
    r2 = run_rig(["plan", root], home)
    assert r1.code == 0
    assert r1.stdout == r2.stdout
