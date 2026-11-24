import json

from conftest import write

GOOD = 'version: "1"\nschema: "module"\n'


def ok_plan(r):
    assert r.code == 0, r.stderr
    return r.out_json()


def err(r, kind):
    assert r.code == 1, r.stdout
    e = r.err_json()
    assert e["error"] == kind
    return e


def test_full_example_ordering(rig, cfg, home):
    write(cfg, "git/config.yaml", GOOD +
          "os:\n  name: macos\n  package_manager: brew\n"
          "  packages: [zlib, coreutils, git]\n"
          "  applications: [slack, firefox]\n"
          "actions:\n"
          "  - type: run\n    source: setup.sh\n    destination: ~/ignored\n    elevated: true\n"
          "  - type: link\n    source: gitconfig\n    destination: ~/.gitconfig\n"
          "  - type: copy\n    source: logo.png\n    destination: ~/config/logo.png\n")
    for n in ["setup.sh", "gitconfig", "logo.png"]:
        write(cfg, f"git/{n}", "x")
    m = cfg / "git"
    out = ok_plan(rig("plan", cfg))
    assert out == {"modules": [{"name": "git", "actions": [
        {"type": "install_package", "manager": "brew", "package": "coreutils"},
        {"type": "install_package", "manager": "brew", "package": "git"},
        {"type": "install_package", "manager": "brew", "package": "zlib"},
        {"type": "install_application", "manager": "brew", "application": "firefox"},
        {"type": "install_application", "manager": "brew", "application": "slack"},
        {"type": "run", "source": str(m / "setup.sh"), "elevated": True},
        {"type": "link", "source": str(m / "gitconfig"), "destination": str(home / ".gitconfig"),
         "elevated": False},
        {"type": "copy", "source": str(m / "logo.png"), "destination": str(home / "config/logo.png"),
         "elevated": False},
    ]}]}


def test_modules_sorted_and_nested_names(rig, cfg):
    write(cfg, "zsh/config.yaml", GOOD)
    write(cfg, "a/b/config.json", json.dumps({"version": "1", "schema": "module"}))
    write(cfg, "git/config.yml", GOOD)
    out = ok_plan(rig("plan", cfg))
    assert out == {"modules": [
        {"name": "a/b", "actions": []},
        {"name": "git", "actions": []},
        {"name": "zsh", "actions": []},
    ]}


def test_absolute_destination_kept(rig, cfg):
    write(cfg, "m/config.yaml", GOOD + "actions:\n  - type: copy\n    source: f\n    destination: /etc/f\n")
    write(cfg, "m/f", "x")
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [
        {"type": "copy", "source": str(cfg / "m/f"), "destination": "/etc/f", "elevated": False}]


def test_source_in_subdirectory(rig, cfg, home):
    write(cfg, "m/config.yaml", GOOD + "actions:\n  - type: link\n    source: sub/f\n    destination: ~/f\n")
    write(cfg, "m/sub/f", "x")
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [
        {"type": "link", "source": str(cfg / "m/sub/f"), "destination": str(home / "f"), "elevated": False}]


def test_hidden_modifier(rig, cfg, home):
    write(cfg, "m/config.yaml", GOOD + "actions:\n"
          "  - type: link\n    source: bashrc\n    destination: ~/bashrc\n    hidden: true\n"
          "  - type: link\n    source: bashrc\n    destination: ~/.already\n    hidden: true\n"
          "  - type: copy\n    source: bashrc\n    destination: /opt/d/plain\n    hidden: false\n")
    write(cfg, "m/bashrc", "x")
    src = str(cfg / "m/bashrc")
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [
        {"type": "link", "source": src, "destination": str(home / ".bashrc"), "elevated": False},
        {"type": "link", "source": src, "destination": str(home / ".already"), "elevated": False},
        {"type": "copy", "source": src, "destination": "/opt/d/plain", "elevated": False},
    ]


def test_wildcard_expansion(rig, cfg, home):
    write(cfg, "dots/config.yaml", GOOD + 'actions:\n  - type: link\n    source: "*"\n'
          "    destination: ~/conf/\n    elevated: true\n")
    for n in ["zeta", "alpha", "mid.txt"]:
        write(cfg, f"dots/{n}", "x")
    write(cfg, "dots/.hidden", "x")
    write(cfg, "dots/extra.json", '{"a": 1}')
    write(cfg, "dots/extra.yml", "a: 1\n")
    write(cfg, "dots/subdir/inner", "x")
    m = cfg / "dots"
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [
        {"type": "link", "source": str(m / n), "destination": str(home / "conf" / n), "elevated": True}
        for n in ["alpha", "mid.txt", "zeta"]
    ]


def test_wildcard_with_hidden(rig, cfg):
    write(cfg, "dots/config.yaml", GOOD + 'actions:\n  - type: copy\n    source: "*"\n'
          "    destination: /opt/h/\n    hidden: true\n")
    write(cfg, "dots/vimrc", "x")
    write(cfg, "dots/bashrc", "x")
    m = cfg / "dots"
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [
        {"type": "copy", "source": str(m / "bashrc"), "destination": "/opt/h/.bashrc", "elevated": False},
        {"type": "copy", "source": str(m / "vimrc"), "destination": "/opt/h/.vimrc", "elevated": False},
    ]


def test_wildcard_zero_matches(rig, cfg):
    write(cfg, "m/config.yaml", GOOD + 'actions:\n  - type: link\n    source: "*"\n    destination: ~/x/\n')
    out = ok_plan(rig("plan", cfg))
    assert out == {"modules": [{"name": "m", "actions": []}]}


def test_wildcard_preserves_config_order_between_actions(rig, cfg, home):
    write(cfg, "m/config.yaml", GOOD + "actions:\n"
          "  - type: run\n    source: z.sh\n"
          '  - type: link\n    source: "*"\n    destination: ~/w/\n'
          "  - type: copy\n    source: a.sh\n    destination: ~/a.sh\n")
    write(cfg, "m/z.sh", "x")
    write(cfg, "m/a.sh", "x")
    m = cfg / "m"
    out = ok_plan(rig("plan", cfg))
    assert out["modules"][0]["actions"] == [
        {"type": "run", "source": str(m / "z.sh"), "elevated": False},
        {"type": "link", "source": str(m / "a.sh"), "destination": str(home / "w/a.sh"), "elevated": False},
        {"type": "link", "source": str(m / "z.sh"), "destination": str(home / "w/z.sh"), "elevated": False},
        {"type": "copy", "source": str(m / "a.sh"), "destination": str(home / "a.sh"), "elevated": False},
    ]


def test_root_level_config_not_a_module(rig, cfg):
    write(cfg, "root.yaml", GOOD)
    write(cfg, "git/config.yaml", GOOD)
    out = ok_plan(rig("plan", cfg))
    assert out == {"modules": [{"name": "git", "actions": []}]}


def _os_tree(cfg):
    write(cfg, "mac/config.yaml", GOOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [a]\n")
    write(cfg, "lin/config.yaml", GOOD + "os:\n  name: linux\n  package_manager: apt\n  packages: [b]\n")
    write(cfg, "any/config.yaml", GOOD)


def names(out):
    return [m["name"] for m in out["modules"]]


def test_no_filters_includes_all(rig, cfg):
    _os_tree(cfg)
    out = ok_plan(rig("plan", cfg))
    assert names(out) == ["any", "lin", "mac"]
    lin = out["modules"][1]
    assert lin["actions"] == [{"type": "install_package", "manager": "apt", "package": "b"}]


def test_os_filter(rig, cfg):
    _os_tree(cfg)
    assert names(ok_plan(rig("plan", cfg, "--os", "macos"))) == ["any", "mac"]
    assert names(ok_plan(rig("plan", cfg, "--os", "linux"))) == ["any", "lin"]


def test_module_filter(rig, cfg):
    _os_tree(cfg)
    assert names(ok_plan(rig("plan", cfg, "--module", "mac"))) == ["mac"]
    assert names(ok_plan(rig("plan", cfg, "--module", "mac", "lin", "nope"))) == ["lin", "mac"]


def test_module_and_os_intersection(rig, cfg):
    _os_tree(cfg)
    assert names(ok_plan(rig("plan", cfg, "--os", "linux", "--module", "mac", "lin"))) == ["lin"]


def test_filters_exclude_all(rig, cfg):
    _os_tree(cfg)
    r = rig("plan", cfg, "--os", "linux", "--module", "mac")
    assert r.code == 0
    assert r.out_json() == {"modules": []}
    r = rig("plan", cfg, "--module", "unknown")
    assert r.code == 0
    assert r.out_json() == {"modules": []}


def test_file_not_found(rig, cfg):
    write(cfg, "git/config.yaml", GOOD + "actions:\n  - type: link\n    source: missing.txt\n"
          "    destination: ~/x\n")
    r = rig("plan", cfg)
    e = err(r, "file_not_found")
    assert "module 'git'" in e["details"]
    assert "missing source file 'missing.txt'" in e["details"]
    assert r.stdout.strip() == ""


def test_file_not_found_run_action(rig, cfg):
    write(cfg, "tools/config.yaml", GOOD + "actions:\n  - type: run\n    source: setup.sh\n")
    e = err(rig("plan", cfg), "file_not_found")
    assert "module 'tools'" in e["details"]
    assert "missing source file 'setup.sh'" in e["details"]


def test_validation_failed_matches_validate(rig, cfg):
    write(cfg, "git/config.yaml", GOOD)
    write(cfg, "bad/config.yaml", 'version: 1\n')
    write(cfg, "dup/a.yaml", GOOD)
    write(cfg, "dup/b.yaml", GOOD)
    v = rig("validate", cfg)
    assert v.code == 1
    r = rig("plan", cfg)
    e = err(r, "validation_failed")
    assert e["details"] == v.out_json()
    assert r.stdout.strip() == ""


def test_parse_error_only_is_validation_failed(rig, cfg):
    write(cfg, "bad/config.json", '{"version": ')
    v = rig("validate", cfg)
    e = err(rig("plan", cfg), "validation_failed")
    assert e["details"] == v.out_json()
    assert e["details"]["valid"] is False


def test_no_configs_empty_dir(rig, cfg):
    r = rig("plan", cfg)
    e = err(r, "no_configs")
    assert isinstance(e["details"], str)


def test_no_configs_only_unversioned(rig, cfg):
    write(cfg, "git/data.yaml", "foo: bar\n")
    write(cfg, "git/x.json", "[]")
    write(cfg, ".git/config.yaml", GOOD)
    err(rig("plan", cfg), "no_configs")


def test_validation_precedes_missing_file(rig, cfg):
    write(cfg, "git/config.yaml", GOOD + "actions:\n  - type: link\n    source: missing\n    destination: ~/x\n")
    write(cfg, "bad/config.yaml", 'version: "9"\nschema: "module"\n')
    err(rig("plan", cfg), "validation_failed")


def test_plan_does_not_mutate_home(rig, cfg, home):
    write(cfg, "m/config.yaml", GOOD + "actions:\n  - type: copy\n    source: f\n    destination: ~/f\n"
          "  - type: link\n    source: f\n    destination: ~/g\n")
    write(cfg, "m/f", "x")
    ok_plan(rig("plan", cfg))
    # Only the planned destinations are checked: some interpreters (e.g. macOS
    # system Python) write bytecode caches under $HOME/Library on their own.
    assert not (home / "f").exists()
    assert not (home / "g").exists()
    assert not (home / "f").is_symlink()
    assert not (home / "g").is_symlink()
