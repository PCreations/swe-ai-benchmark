"""Acceptance tests for `python rig.py plan <dir>`."""


def mod(**extra):
    cfg = {"version": "1", "schema": "module"}
    cfg.update(extra)
    return cfg


def module_names(plan):
    return [m["name"] for m in plan["modules"]]


def test_full_example_plan(rig, tree, home):
    tree.write("git/config.yaml", """\
version: "1"
schema: "module"
os:
  name: macos
  package_manager: brew
  packages:
    - zlib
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
    destination: /ignored
    elevated: true
""")
    for f in ("gitconfig", "logo.png", "setup.sh"):
        tree.write(f"git/{f}", "x")
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    g = tree.path / "git"
    assert r.out_json() == {"modules": [{"name": "git", "actions": [
        {"type": "install_package", "manager": "brew", "package": "coreutils"},
        {"type": "install_package", "manager": "brew", "package": "zlib"},
        {"type": "install_application", "manager": "brew", "application": "firefox"},
        {"type": "install_application", "manager": "brew", "application": "slack"},
        {"type": "link", "source": str(g / "gitconfig"),
         "destination": str(home / ".gitconfig"), "elevated": False},
        {"type": "copy", "source": str(g / "logo.png"),
         "destination": str(home / "config" / "logo.png"), "elevated": False},
        {"type": "run", "source": str(g / "setup.sh"), "elevated": True},
    ]}]}


def test_modules_sorted_and_nested_names(rig, tree):
    tree.write("zsh/rig.json", mod())
    tree.write("apps/vim/rig.json", mod())
    tree.write("git/rig.json", mod())
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    plan = r.out_json()
    assert module_names(plan) == ["apps/vim", "git", "zsh"]
    for m in plan["modules"]:
        assert m["actions"] == []


def test_root_level_config_not_a_module(rig, tree):
    tree.write("rig.json", mod(actions=[{"type": "run", "source": "x"}]))
    tree.write("git/rig.json", mod())
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert module_names(r.out_json()) == ["git"]


def test_file_actions_keep_config_order(rig, tree, home):
    for f in ("b", "a", "c"):
        tree.write(f"m/{f}", "x")
    tree.write("m/rig.json", mod(actions=[
        {"type": "run", "source": "b"},
        {"type": "copy", "source": "a", "destination": "/opt/a"},
        {"type": "link", "source": "c", "destination": "~/c"},
    ]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [(a["type"], a["source"]) for a in acts] == [
        ("run", str(tree.path / "m" / "b")),
        ("copy", str(tree.path / "m" / "a")),
        ("link", str(tree.path / "m" / "c")),
    ]
    assert acts[1]["destination"] == "/opt/a"
    assert acts[2]["destination"] == str(home / "c")
    assert "destination" not in acts[0]


def test_nested_source_path(rig, tree, home):
    tree.write("m/files/conf.ini", "x")
    tree.write("m/rig.json", mod(actions=[
        {"type": "copy", "source": "files/conf.ini", "destination": "~/conf.ini"}]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    act = r.out_json()["modules"][0]["actions"][0]
    assert act == {"type": "copy", "source": str(tree.path / "m" / "files" / "conf.ini"),
                   "destination": str(home / "conf.ini"), "elevated": False}


def test_hidden_modifier(rig, tree, home):
    tree.write("m/vimrc", "x")
    tree.write("m/.zshrc", "x")
    tree.write("m/rig.json", mod(actions=[
        {"type": "link", "source": "vimrc", "destination": "~/cfg/vimrc", "hidden": True},
        {"type": "link", "source": ".zshrc", "destination": "~/.zshrc", "hidden": True},
        {"type": "link", "source": "vimrc", "destination": "/etc/vimrc", "hidden": False},
    ]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["destination"] for a in acts] == [
        str(home / "cfg" / ".vimrc"), str(home / ".zshrc"), "/etc/vimrc"]


def test_wildcard_expansion(rig, tree, home):
    for f in ("zeta.txt", "alpha.sh", "Mid", ".hidden"):
        tree.write(f"m/{f}", "x")
    # non-versioned (ignored) config-extension files must be parseable, since
    # parse errors in discovered files make the plan fail validation.
    tree.write("m/extra.yml", "name: extra\n")
    tree.write("m/data.json", {"name": "data"})
    tree.write("m/sub/inner.txt", "x")
    tree.write("m/rig.yaml", """\
version: "1"
schema: module
actions:
  - type: copy
    source: "*"
    destination: ~/out/
    elevated: true
""")
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    names = sorted(["zeta.txt", "alpha.sh", "Mid"])
    assert acts == [
        {"type": "copy", "source": str(tree.path / "m" / n),
         "destination": str(home / "out") + "/" + n, "elevated": True}
        for n in names
    ]


def test_wildcard_hidden(rig, tree, home):
    tree.write("m/b", "x")
    tree.write("m/a", "x")
    tree.write("m/rig.json", mod(actions=[
        {"type": "link", "source": "*", "destination": "/etc/conf/", "hidden": True}]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["destination"] for a in acts] == ["/etc/conf/.a", "/etc/conf/.b"]
    assert [a["source"] for a in acts] == [str(tree.path / "m" / "a"),
                                          str(tree.path / "m" / "b")]


def test_wildcard_zero_matches(rig, tree):
    tree.write("m/.hidden", "x")
    tree.write("m/rig.json", mod(actions=[
        {"type": "copy", "source": "*", "destination": "~/x/"}]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "m", "actions": []}]}


def test_wildcard_interleaved_with_config_order(rig, tree, home):
    tree.write("m/b", "x")
    tree.write("m/a", "x")
    tree.write("m/rig.json", mod(
        os={"name": "linux", "package_manager": "apt", "packages": ["git"]},
        actions=[
            {"type": "run", "source": "b"},
            {"type": "link", "source": "*", "destination": "~/"},
            {"type": "run", "source": "a"},
        ]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["install_package", "run", "link", "link", "run"]
    assert acts[0] == {"type": "install_package", "manager": "apt", "package": "git"}
    assert acts[2]["destination"] == str(home) + "/a"
    assert acts[3]["destination"] == str(home) + "/b"


def test_os_filter(rig, tree):
    tree.write("mac/rig.json", mod(os={"name": "macos"}))
    tree.write("lin/rig.json", mod(os={"name": "linux"}))
    tree.write("any/rig.json", mod())
    r = rig("plan", tree.path)
    assert r.code == 0
    assert module_names(r.out_json()) == ["any", "lin", "mac"]
    r = rig("plan", tree.path, "--os", "linux")
    assert r.code == 0, r.stderr
    assert module_names(r.out_json()) == ["any", "lin"]
    r = rig("plan", tree.path, "--os", "macos")
    assert r.code == 0, r.stderr
    assert module_names(r.out_json()) == ["any", "mac"]


def test_module_filter(rig, tree):
    for n in ("a", "b", "c"):
        tree.write(f"{n}/rig.json", mod())
    r = rig("plan", tree.path, "--module", "c", "a", "nope")
    assert r.code == 0, r.stderr
    assert module_names(r.out_json()) == ["a", "c"]
    r = rig("plan", tree.path, "--module", "b")
    assert module_names(r.out_json()) == ["b"]


def test_module_and_os_intersection(rig, tree):
    tree.write("mac/rig.json", mod(os={"name": "macos"}))
    tree.write("lin/rig.json", mod(os={"name": "linux"}))
    tree.write("any/rig.json", mod())
    r = rig("plan", tree.path, "--os", "linux", "--module", "mac", "lin")
    assert r.code == 0, r.stderr
    assert module_names(r.out_json()) == ["lin"]
    r = rig("plan", tree.path, "--module", "mac", "--os", "linux")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}


def test_filters_exclude_all(rig, tree):
    tree.write("a/rig.json", mod())
    r = rig("plan", tree.path, "--module", "zzz")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}


def test_validation_failed_matches_validate(rig, tree):
    tree.write("a/rig.json", mod())
    tree.write("b/rig.json", {"version": "9"})
    tree.write("c/rig.yaml", "version: [\n")
    v = rig("validate", tree.path)
    assert v.code == 1
    r = rig("plan", tree.path)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == v.out_json()
    assert r.stdout.strip() == ""


def test_validation_failed_duplicate_module(rig, tree):
    tree.write("git/a.json", mod())
    tree.write("git/b.json", mod())
    r = rig("plan", tree.path)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == rig("validate", tree.path).out_json()


def test_validation_failed_only_parse_errors(rig, tree):
    tree.write("x/rig.json", "{bad")
    tree.write("y/notes.yaml", "a: 1\n")
    r = rig("plan", tree.path)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"]["valid"] is False


def test_root_parse_error_validation_failed(rig, tree):
    tree.write("broken.yaml", "key: [oops\n")
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_file_not_found(rig, tree):
    tree.write("git/present", "x")
    tree.write("git/rig.json", mod(actions=[
        {"type": "copy", "source": "present", "destination": "~/p"},
        {"type": "link", "source": "missing.txt", "destination": "~/m"}]))
    r = rig("plan", tree.path)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "file_not_found"
    assert isinstance(err["details"], str)
    assert "module 'git'" in err["details"]
    assert "missing source file 'missing.txt'" in err["details"]
    assert r.stdout.strip() == ""


def test_file_not_found_run_action(rig, tree):
    tree.write("tools/rig.json", mod(actions=[{"type": "run", "source": "setup.sh"}]))
    r = rig("plan", tree.path)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "file_not_found"
    assert "module 'tools'" in err["details"]
    assert "setup.sh" in err["details"]


def test_no_configs_empty(rig, tree):
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.err_json()["error"] == "no_configs"
    assert "details" in r.err_json()


def test_no_configs_only_unversioned(rig, tree):
    tree.write("a/foo.yaml", "name: x\n")
    tree.write("b/bar.json", {"a": 1})
    tree.write("c/readme.txt", "hello")
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.err_json()["error"] == "no_configs"


def test_plan_does_not_mutate(rig, tree, home):
    tree.write("m/f", "x")
    tree.write("m/rig.json", mod(actions=[
        {"type": "link", "source": "f", "destination": "~/f"},
        {"type": "copy", "source": "*", "destination": "~/d/"}]))
    before = sorted(p.relative_to(tree.path) for p in tree.path.rglob("*"))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert list(home.iterdir()) == []
    assert sorted(p.relative_to(tree.path) for p in tree.path.rglob("*")) == before


def test_plan_deterministic(rig, tree):
    for f in ("c", "a", "b"):
        tree.write(f"m/{f}", "x")
    tree.write("m/rig.json", mod(
        os={"name": "macos", "package_manager": "brew", "packages": ["z", "a", "m"]},
        actions=[{"type": "link", "source": "*", "destination": "~/"}]))
    tree.write("n/rig.json", mod())
    results = [rig("plan", tree.path) for _ in range(3)]
    assert all(r.code == 0 for r in results), results[0].stderr
    outs = {r.stdout for r in results}
    assert len(outs) == 1
    pkgs = [a["package"] for a in results[0].out_json()["modules"][0]["actions"]
            if a["type"] == "install_package"]
    assert pkgs == ["a", "m", "z"]
