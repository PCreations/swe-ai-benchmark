import json

from helpers import HOME, module, run, stderr_json, stdout_json, write


def plan_ok(*args):
    p = run("plan", *args)
    assert p.returncode == 0, p.stdout + p.stderr
    return stdout_json(p)


def names(plan):
    return [m["name"] for m in plan["modules"]]


def test_spec_example_plan(tmp_path):
    g = tmp_path / "git"
    write(tmp_path, "git/config.yaml", """version: "1"
schema: "module"
os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
  applications:
    - firefox
actions:
  - type: link
    source: gitconfig
    destination: ~/.gitconfig
  - type: copy
    source: logo.png
    destination: ~/config/logo.png
    hidden: false
    elevated: false
  - type: run
    source: setup.sh
    destination: /ignored
    elevated: true
""")
    for f in ("gitconfig", "logo.png", "setup.sh"):
        write(g, f, "x")
    out = plan_ok(tmp_path)
    assert out == {
        "modules": [
            {
                "name": "git",
                "actions": [
                    {"type": "install_package", "manager": "brew", "package": "coreutils"},
                    {"type": "install_application", "manager": "brew", "application": "firefox"},
                    {"type": "link", "source": str(g / "gitconfig"),
                     "destination": HOME + "/.gitconfig", "elevated": False},
                    {"type": "copy", "source": str(g / "logo.png"),
                     "destination": HOME + "/config/logo.png", "elevated": False},
                    {"type": "run", "source": str(g / "setup.sh"), "elevated": True},
                ],
            }
        ]
    }


def test_modules_sorted_and_root_config_excluded(tmp_path):
    write(tmp_path, "zsh/m.json", module())
    write(tmp_path, "apps/m.json", module())
    write(tmp_path, "dev/tools/m.json", module())
    write(tmp_path, "root.json", module())
    out = plan_ok(tmp_path)
    assert names(out) == ["apps", "dev/tools", "zsh"]
    for m in out["modules"]:
        assert m["actions"] == []


def test_install_ordering_sorted(tmp_path):
    write(tmp_path, "pk/m.json", module(os={
        "name": "linux", "package_manager": "apt",
        "packages": ["zlib", "curl", "make"],
        "applications": ["vlc", "gimp"],
    }))
    out = plan_ok(tmp_path)
    acts = out["modules"][0]["actions"]
    assert acts == [
        {"type": "install_package", "manager": "apt", "package": "curl"},
        {"type": "install_package", "manager": "apt", "package": "make"},
        {"type": "install_package", "manager": "apt", "package": "zlib"},
        {"type": "install_application", "manager": "apt", "application": "gimp"},
        {"type": "install_application", "manager": "apt", "application": "vlc"},
    ]


def test_file_actions_in_config_order_after_installs(tmp_path):
    d = tmp_path / "m"
    for f in ("z.sh", "a.txt", "m.conf"):
        write(d, f, "x")
    write(tmp_path, "m/rig.json", module(
        actions=[
            {"type": "run", "source": "z.sh"},
            {"type": "copy", "source": "a.txt", "destination": "/opt/a.txt"},
            {"type": "link", "source": "m.conf", "destination": "~/m.conf", "elevated": True},
        ],
        os={"name": "linux", "package_manager": "yum", "packages": ["git"]},
    ))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert acts == [
        {"type": "install_package", "manager": "yum", "package": "git"},
        {"type": "run", "source": str(d / "z.sh"), "elevated": False},
        {"type": "copy", "source": str(d / "a.txt"), "destination": "/opt/a.txt", "elevated": False},
        {"type": "link", "source": str(d / "m.conf"), "destination": HOME + "/m.conf", "elevated": True},
    ]


def test_hidden_modifier(tmp_path):
    d = tmp_path / "m"
    write(d, "vimrc", "x")
    write(d, ".already", "x")
    write(tmp_path, "m/rig.json", module(actions=[
        {"type": "link", "source": "vimrc", "destination": "~/vimrc", "hidden": True},
        {"type": "link", "source": ".already", "destination": "~/.already", "hidden": True},
        {"type": "copy", "source": "vimrc", "destination": "/etc/conf/vimrc", "hidden": True},
    ]))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert [a["destination"] for a in acts] == [
        HOME + "/.vimrc",
        HOME + "/.already",
        "/etc/conf/.vimrc",
    ]


def test_wildcard_expansion(tmp_path):
    d = tmp_path / "dots"
    for f in ("zshrc", "bashrc", "aliases", ".hidden", "extra.yml", "c.yaml"):
        write(d, f, "x")
    # Must be parseable: a malformed .json would be a discovery parse error.
    write(d, "data.json", "{}")
    (d / "subdir").mkdir()
    write(d, "subdir/inner", "x")
    write(tmp_path, "dots/rig.json", module(actions=[
        {"type": "link", "source": "*", "destination": "~/"},
    ]))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert acts == [
        {"type": "link", "source": str(d / f), "destination": HOME + "/" + f, "elevated": False}
        for f in ("aliases", "bashrc", "zshrc")
    ]


def test_wildcard_hidden_and_elevated(tmp_path):
    d = tmp_path / "dots"
    for f in ("b", "a"):
        write(d, f, "x")
    write(tmp_path, "dots/rig.json", module(actions=[
        {"type": "copy", "source": "*", "destination": "/etc/x/", "hidden": True, "elevated": True},
    ]))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert acts == [
        {"type": "copy", "source": str(d / "a"), "destination": "/etc/x/.a", "elevated": True},
        {"type": "copy", "source": str(d / "b"), "destination": "/etc/x/.b", "elevated": True},
    ]


def test_wildcard_zero_matches(tmp_path):
    write(tmp_path, "m/rig.json", module(actions=[
        {"type": "link", "source": "*", "destination": "~/"},
    ]))
    write(tmp_path, "m/.hidden", "x")
    out = plan_ok(tmp_path)
    assert out == {"modules": [{"name": "m", "actions": []}]}


def test_yaml_tilde_home_resolution(tmp_path):
    d = tmp_path / "m"
    write(d, "f", "x")
    write(tmp_path, "m/rig.yaml", 'version: "1"\nschema: module\nactions:\n'
          '  - type: copy\n    source: f\n    destination: "~/sub/f"\n')
    p = run("plan", tmp_path, home="/Users/someone")
    assert p.returncode == 0, p.stderr
    acts = stdout_json(p)["modules"][0]["actions"]
    assert acts[0]["destination"] == "/Users/someone/sub/f"
    assert acts[0]["source"] == str(d / "f")


def _os_tree(tmp_path):
    write(tmp_path, "mac/rig.json", module(os={"name": "macos"}))
    write(tmp_path, "lin/rig.json", module(os={"name": "linux"}))
    write(tmp_path, "any/rig.json", module())


def test_no_os_flag_includes_all(tmp_path):
    _os_tree(tmp_path)
    assert names(plan_ok(tmp_path)) == ["any", "lin", "mac"]


def test_os_flag_filters(tmp_path):
    _os_tree(tmp_path)
    assert names(plan_ok(tmp_path, "--os", "macos")) == ["any", "mac"]
    assert names(plan_ok(tmp_path, "--os", "linux")) == ["any", "lin"]


def test_module_flag_filters(tmp_path):
    _os_tree(tmp_path)
    assert names(plan_ok(tmp_path, "--module", "mac", "any", "nonexistent")) == ["any", "mac"]
    assert names(plan_ok(tmp_path, "--module", "lin")) == ["lin"]


def test_module_and_os_intersection(tmp_path):
    _os_tree(tmp_path)
    assert names(plan_ok(tmp_path, "--os", "linux", "--module", "mac", "lin")) == ["lin"]


def test_filters_exclude_all(tmp_path):
    _os_tree(tmp_path)
    out = plan_ok(tmp_path, "--os", "linux", "--module", "mac")
    assert out == {"modules": []}
    out = plan_ok(tmp_path, "--module", "nope")
    assert out == {"modules": []}


def test_plan_validation_failed_matches_validate(tmp_path):
    write(tmp_path, "good/rig.json", module())
    write(tmp_path, "bad/rig.json", {"version": "1", "schema": "module", "os": {"name": "bsd"}})
    v = run("validate", tmp_path)
    assert v.returncode == 1
    p = run("plan", tmp_path)
    assert p.returncode == 1
    assert p.stdout.strip() == ""
    err = stderr_json(p)
    assert err["error"] == "validation_failed"
    assert err["details"] == json.loads(v.stdout)


def test_plan_parse_error_validation_failed_even_without_configs(tmp_path):
    write(tmp_path, "x/broken.yaml", "version: [oops\n")
    p = run("plan", tmp_path)
    assert p.returncode == 1
    err = stderr_json(p)
    assert err["error"] == "validation_failed"
    assert err["details"] == json.loads(run("validate", tmp_path).stdout)


def test_plan_duplicate_schema_validation_failed(tmp_path):
    write(tmp_path, "git/a.json", module())
    write(tmp_path, "git/b.json", module())
    p = run("plan", tmp_path)
    assert p.returncode == 1
    err = stderr_json(p)
    assert err["error"] == "validation_failed"
    assert "duplicate 'module' schema in 'git'" in json.dumps(err["details"])


def test_plan_file_not_found(tmp_path):
    write(tmp_path, "git/present", "x")
    write(tmp_path, "git/rig.json", module(actions=[
        {"type": "link", "source": "present", "destination": "~/present"},
        {"type": "link", "source": "missing.txt", "destination": "~/missing.txt"},
    ]))
    p = run("plan", tmp_path)
    assert p.returncode == 1
    assert p.stdout.strip() == ""
    err = stderr_json(p)
    assert err["error"] == "file_not_found"
    assert "module 'git'" in err["details"]
    assert "missing source file 'missing.txt'" in err["details"]


def test_plan_file_not_found_run_action(tmp_path):
    write(tmp_path, "sh/rig.json", module(actions=[{"type": "run", "source": "install.sh"}]))
    p = run("plan", tmp_path)
    assert p.returncode == 1
    err = stderr_json(p)
    assert err["error"] == "file_not_found"
    assert "module 'sh'" in err["details"]
    assert "install.sh" in err["details"]


def test_plan_no_configs_empty_dir(tmp_path):
    p = run("plan", tmp_path)
    assert p.returncode == 1
    err = stderr_json(p)
    assert err["error"] == "no_configs"
    assert isinstance(err["details"], str)


def test_plan_no_configs_only_unversioned(tmp_path):
    write(tmp_path, "a/b.yaml", "foo: bar\n")
    write(tmp_path, "a/c.json", '{"x": 1}')
    p = run("plan", tmp_path)
    assert p.returncode == 1
    assert stderr_json(p)["error"] == "no_configs"


def test_plan_is_dry_run(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    d = tmp_path / "cfg" / "m"
    write(d, "f", "x")
    write(d, "s.sh", "touch " + str(tmp_path / "ran") + "\n")
    write(tmp_path, "cfg/m/rig.json", module(actions=[
        {"type": "link", "source": "f", "destination": "~/f"},
        {"type": "copy", "source": "f", "destination": "~/g"},
        {"type": "run", "source": "s.sh"},
    ]))
    p = run("plan", tmp_path / "cfg", home=str(home))
    assert p.returncode == 0, p.stderr
    acts = stdout_json(p)["modules"][0]["actions"]
    assert acts[0]["destination"] == str(home / "f")
    assert list(home.iterdir()) == []
    assert not (tmp_path / "ran").exists()


def test_plan_deterministic(tmp_path):
    d = tmp_path / "m"
    for f in ("c", "a", "b"):
        write(d, f, "x")
    write(tmp_path, "m/rig.json", module(actions=[{"type": "link", "source": "*", "destination": "~/"}]))
    write(tmp_path, "n/rig.json", module())
    a = run("plan", tmp_path)
    b = run("plan", tmp_path)
    assert a.returncode == 0
    assert json.loads(a.stdout) == json.loads(b.stdout)
