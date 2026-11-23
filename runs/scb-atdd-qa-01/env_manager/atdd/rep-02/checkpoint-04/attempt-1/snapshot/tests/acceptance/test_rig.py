import json

from conftest import write


def mod(**kw):
    d = {"version": "1", "schema": "module"}
    d.update(kw)
    return d


def errors_text(entry):
    return json.dumps(entry.get("errors", []))


def file_entry(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f
    raise AssertionError(f"{path} not in {payload['files']}")


# ---------------------------------------------------------------- validate


def test_validate_valid_tree_yaml(rig, cfgdir):
    write(cfgdir, "git/config.yaml", 'version: "1"\nschema: "module"\n')
    write(cfgdir, "zsh/config.yml", 'version: "1"\nschema: module\n')
    write(cfgdir, "brew/c.json", mod())
    r = rig("validate", cfgdir)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "valid": True,
        "files": [
            {"path": "brew/c.json", "valid": True},
            {"path": "git/config.yaml", "valid": True},
            {"path": "zsh/config.yml", "valid": True},
        ],
    }


def test_validate_ignores_non_versioned_and_other_extensions(rig, cfgdir):
    write(cfgdir, "git/config.yaml", mod())
    write(cfgdir, "git/other.yaml", "foo: bar\n")
    write(cfgdir, "git/data.json", {"name": "x"})
    write(cfgdir, "git/notes.txt", "version: 1\n")
    r = rig("validate", cfgdir)
    assert r.code == 0
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "git/config.yaml", "valid": True}],
    }


def test_validate_skips_dot_git_directory(rig, cfgdir):
    write(cfgdir, "git/config.yaml", mod())
    write(cfgdir, ".git/broken.yaml", 'version: "9"\n')
    write(cfgdir, "sub/.git/bad.json", "{not json")
    r = rig("validate", cfgdir)
    assert r.code == 0
    assert [f["path"] for f in r.out_json()["files"]] == ["git/config.yaml"]


def test_validate_empty_dir_is_valid(rig, cfgdir):
    r = rig("validate", cfgdir)
    assert r.code == 0
    assert r.out_json() == {"valid": True, "files": []}


def test_validate_invalid_file_reports_errors(rig, cfgdir):
    write(cfgdir, "a/config.yaml", mod())
    write(cfgdir, "b/config.yaml", mod(os={"name": "windows"}))
    r = rig("validate", cfgdir)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    assert [f["path"] for f in p["files"]] == ["a/config.yaml", "b/config.yaml"]
    good = file_entry(p, "a/config.yaml")
    assert good == {"path": "a/config.yaml", "valid": True}
    bad = file_entry(p, "b/config.yaml")
    assert bad["valid"] is False
    assert isinstance(bad["errors"], list) and bad["errors"]


def test_validate_valid_has_no_errors_key(rig, cfgdir):
    write(cfgdir, "a/config.yaml", mod())
    r = rig("validate", cfgdir)
    assert "errors" not in r.out_json()["files"][0]


def test_validate_parse_error(rig, cfgdir):
    write(cfgdir, "a/config.json", '{"version": "1", ')
    r = rig("validate", cfgdir)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    e = file_entry(p, "a/config.json")
    assert e["valid"] is False
    assert "parse error:" in errors_text(e)


def test_validate_yaml_parse_error(rig, cfgdir):
    write(cfgdir, "a/config.yaml", "version: \"1\"\nschema: [unclosed\n")
    r = rig("validate", cfgdir)
    assert r.code == 1
    assert "parse error:" in errors_text(file_entry(r.out_json(), "a/config.yaml"))


def test_version_not_string(rig, cfgdir):
    write(cfgdir, "a/config.json", {"version": 1, "schema": "module"})
    r = rig("validate", cfgdir)
    assert r.code == 1
    assert "version: must be a string" in errors_text(
        file_entry(r.out_json(), "a/config.json")
    )


def test_unsupported_version(rig, cfgdir):
    write(cfgdir, "a/config.yaml", 'version: "2"\nschema: module\n')
    r = rig("validate", cfgdir)
    assert r.code == 1
    assert "unsupported version '2'" in errors_text(
        file_entry(r.out_json(), "a/config.yaml")
    )


def test_version_and_schema_errors_in_order(rig, cfgdir):
    write(cfgdir, "a/config.yaml", 'version: "2"\n')
    r = rig("validate", cfgdir)
    assert r.code == 1
    errs = [json.dumps(e) for e in file_entry(r.out_json(), "a/config.yaml")["errors"]]
    assert len(errs) >= 2
    vi = next(i for i, e in enumerate(errs) if "unsupported version '2'" in e)
    si = next(
        i for i, e in enumerate(errs) if "schema" in e and "version" not in e
    )
    assert vi < si


def test_unknown_schema_invalid(rig, cfgdir):
    write(cfgdir, "a/config.yaml", mod(schema="other"))
    r = rig("validate", cfgdir)
    assert r.code == 1
    assert file_entry(r.out_json(), "a/config.yaml")["valid"] is False


def test_missing_schema_invalid(rig, cfgdir):
    write(cfgdir, "a/config.yaml", {"version": "1"})
    r = rig("validate", cfgdir)
    assert r.code == 1
    assert "schema" in errors_text(file_entry(r.out_json(), "a/config.yaml"))


def _assert_invalid(rig, cfgdir, cfg):
    write(cfgdir, "m/config.json", cfg)
    r = rig("validate", cfgdir)
    assert r.code == 1, r.stdout
    p = r.out_json()
    assert p["valid"] is False
    e = file_entry(p, "m/config.json")
    assert e["valid"] is False
    assert e["errors"]


def _assert_valid(rig, cfgdir, cfg):
    write(cfgdir, "m/config.json", cfg)
    r = rig("validate", cfgdir)
    assert r.code == 0, r.stdout
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "m/config.json", "valid": True}],
    }


def test_os_not_object(rig, cfgdir):
    _assert_invalid(rig, cfgdir, mod(os="macos"))


def test_os_name_missing(rig, cfgdir):
    _assert_invalid(rig, cfgdir, mod(os={}))


def test_os_name_bad_value(rig, cfgdir):
    _assert_invalid(rig, cfgdir, mod(os={"name": "windows"}))


def test_os_name_linux_valid(rig, cfgdir):
    _assert_valid(rig, cfgdir, mod(os={"name": "linux"}))


def test_packages_require_package_manager(rig, cfgdir):
    _assert_invalid(rig, cfgdir, mod(os={"name": "macos", "packages": ["git"]}))


def test_applications_require_package_manager(rig, cfgdir):
    _assert_invalid(
        rig, cfgdir, mod(os={"name": "macos", "applications": ["firefox"]})
    )


def test_bad_package_manager(rig, cfgdir):
    _assert_invalid(
        rig,
        cfgdir,
        mod(os={"name": "linux", "package_manager": "pacman", "packages": ["git"]}),
    )


def test_packages_not_list(rig, cfgdir):
    _assert_invalid(
        rig, cfgdir, mod(os={"name": "linux", "package_manager": "apt", "packages": "git"})
    )


def test_packages_empty_string_item(rig, cfgdir):
    _assert_invalid(
        rig,
        cfgdir,
        mod(os={"name": "linux", "package_manager": "apt", "packages": ["git", ""]}),
    )


def test_applications_non_string_item(rig, cfgdir):
    _assert_invalid(
        rig,
        cfgdir,
        mod(os={"name": "linux", "package_manager": "yum", "applications": [3]}),
    )


def test_actions_not_list(rig, cfgdir):
    _assert_invalid(rig, cfgdir, mod(actions={"type": "run"}))


def test_action_not_object(rig, cfgdir):
    _assert_invalid(rig, cfgdir, mod(actions=["run"]))


def test_action_missing_type(rig, cfgdir):
    write(cfgdir, "m/x.sh", "")
    _assert_invalid(rig, cfgdir, mod(actions=[{"source": "x.sh"}]))


def test_action_unknown_type(rig, cfgdir):
    write(cfgdir, "m/x.sh", "")
    _assert_invalid(rig, cfgdir, mod(actions=[{"type": "move", "source": "x.sh"}]))


def test_action_missing_source(rig, cfgdir):
    _assert_invalid(rig, cfgdir, mod(actions=[{"type": "run"}]))


def test_action_empty_source(rig, cfgdir):
    _assert_invalid(rig, cfgdir, mod(actions=[{"type": "run", "source": ""}]))


def test_action_absolute_source_invalid(rig, cfgdir):
    _assert_invalid(
        rig,
        cfgdir,
        mod(actions=[{"type": "link", "source": "/etc/hosts", "destination": "~/h"}]),
    )


def test_link_requires_destination(rig, cfgdir):
    write(cfgdir, "m/x", "")
    _assert_invalid(rig, cfgdir, mod(actions=[{"type": "link", "source": "x"}]))


def test_copy_requires_destination(rig, cfgdir):
    write(cfgdir, "m/x", "")
    _assert_invalid(rig, cfgdir, mod(actions=[{"type": "copy", "source": "x"}]))


def test_relative_destination_invalid(rig, cfgdir):
    write(cfgdir, "m/x", "")
    _assert_invalid(
        rig,
        cfgdir,
        mod(actions=[{"type": "copy", "source": "x", "destination": "home/x"}]),
    )


def test_wildcard_destination_requires_trailing_slash(rig, cfgdir):
    _assert_invalid(
        rig,
        cfgdir,
        mod(actions=[{"type": "copy", "source": "*", "destination": "~/conf"}]),
    )


def test_hidden_not_bool(rig, cfgdir):
    write(cfgdir, "m/x", "")
    _assert_invalid(
        rig,
        cfgdir,
        mod(actions=[{"type": "link", "source": "x", "destination": "~/x", "hidden": "yes"}]),
    )


def test_elevated_not_bool(rig, cfgdir):
    write(cfgdir, "m/x", "")
    _assert_invalid(
        rig, cfgdir, mod(actions=[{"type": "run", "source": "x", "elevated": 1}])
    )


def test_run_without_destination_valid(rig, cfgdir):
    write(cfgdir, "m/x.sh", "")
    _assert_valid(rig, cfgdir, mod(actions=[{"type": "run", "source": "x.sh"}]))


def test_full_valid_module(rig, cfgdir):
    write(cfgdir, "m/x", "")
    _assert_valid(
        rig,
        cfgdir,
        mod(
            os={
                "name": "macos",
                "package_manager": "brew",
                "packages": ["a"],
                "applications": ["b"],
            },
            actions=[
                {
                    "type": "link",
                    "source": "x",
                    "destination": "/opt/x",
                    "hidden": True,
                    "elevated": True,
                },
                {"type": "copy", "source": "*", "destination": "~/d/"},
            ],
        ),
    )


def test_duplicate_module_schema(rig, cfgdir):
    write(cfgdir, "git/a.yaml", mod())
    write(cfgdir, "git/b.yaml", mod())
    r = rig("validate", cfgdir)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    assert "duplicate 'module' schema in 'git'" in json.dumps(p["files"])


def test_duplicate_module_schema_nested_name(rig, cfgdir):
    write(cfgdir, "tools/git/a.yaml", mod())
    write(cfgdir, "tools/git/b.json", mod())
    r = rig("validate", cfgdir)
    assert r.code == 1
    assert "duplicate 'module' schema in 'tools/git'" in r.stdout


# ---------------------------------------------------------------- plan


def test_plan_full_example(rig, cfgdir, home):
    write(cfgdir, "git/gitconfig", "")
    write(cfgdir, "git/logo.png", "")
    write(cfgdir, "git/setup.sh", "")
    write(
        cfgdir,
        "git/config.yaml",
        """version: "1"
schema: "module"
os:
  name: macos
  package_manager: brew
  packages:
    - zsh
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
  - type: run
    source: setup.sh
    destination: ~/ignored
    elevated: true
""",
    )
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "modules": [
            {
                "name": "git",
                "actions": [
                    {"type": "install_package", "manager": "brew", "package": "coreutils"},
                    {"type": "install_package", "manager": "brew", "package": "zsh"},
                    {"type": "install_application", "manager": "brew", "application": "firefox"},
                    {"type": "install_application", "manager": "brew", "application": "slack"},
                    {
                        "type": "link",
                        "source": f"{cfgdir}/git/gitconfig",
                        "destination": f"{home}/.gitconfig",
                        "elevated": False,
                    },
                    {
                        "type": "copy",
                        "source": f"{cfgdir}/git/logo.png",
                        "destination": f"{home}/config/logo.png",
                        "elevated": False,
                    },
                    {
                        "type": "run",
                        "source": f"{cfgdir}/git/setup.sh",
                        "elevated": True,
                    },
                ],
            }
        ]
    }


def test_plan_does_not_mutate_host(rig, cfgdir, home):
    write(cfgdir, "git/gitconfig", "x")
    write(
        cfgdir,
        "git/c.json",
        mod(actions=[{"type": "copy", "source": "gitconfig", "destination": "~/.gitconfig"}]),
    )
    r = rig("plan", cfgdir)
    assert r.code == 0
    assert list(home.iterdir()) == []


def test_plan_file_actions_keep_config_order(rig, cfgdir, home):
    for n in ["b", "a", "c"]:
        write(cfgdir, f"m/{n}", "")
    write(
        cfgdir,
        "m/c.json",
        mod(
            actions=[
                {"type": "run", "source": "c"},
                {"type": "copy", "source": "b", "destination": "/opt/b"},
                {"type": "link", "source": "a", "destination": "~/a"},
            ]
        ),
    )
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert acts == [
        {"type": "run", "source": f"{cfgdir}/m/c", "elevated": False},
        {"type": "copy", "source": f"{cfgdir}/m/b", "destination": "/opt/b", "elevated": False},
        {"type": "link", "source": f"{cfgdir}/m/a", "destination": f"{home}/a", "elevated": False},
    ]


def test_plan_modules_sorted_and_nested_names(rig, cfgdir):
    write(cfgdir, "zsh/c.yaml", mod())
    write(cfgdir, "apps/vim/c.yaml", mod())
    write(cfgdir, "apps/c.yaml", mod())
    write(cfgdir, "git/c.json", mod())
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "modules": [
            {"name": "apps", "actions": []},
            {"name": "apps/vim", "actions": []},
            {"name": "git", "actions": []},
            {"name": "zsh", "actions": []},
        ]
    }


def test_plan_root_config_not_a_module(rig, cfgdir):
    write(cfgdir, "root.yaml", mod())
    write(cfgdir, "git/c.yaml", mod())
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["git"]


def test_plan_hidden_modifier(rig, cfgdir, home):
    write(cfgdir, "m/vimrc", "")
    write(cfgdir, "m/.zshrc", "")
    write(
        cfgdir,
        "m/c.json",
        mod(
            actions=[
                {"type": "link", "source": "vimrc", "destination": "~/vimrc", "hidden": True},
                {"type": "link", "source": ".zshrc", "destination": "~/.zshrc", "hidden": True},
                {"type": "copy", "source": "vimrc", "destination": "/etc/sub/vimrc", "hidden": True},
            ]
        ),
    )
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    dests = [a["destination"] for a in r.out_json()["modules"][0]["actions"]]
    assert dests == [f"{home}/.vimrc", f"{home}/.zshrc", "/etc/sub/.vimrc"]


def test_plan_wildcard_expansion(rig, cfgdir, home):
    write(cfgdir, "dots/zeta", "")
    write(cfgdir, "dots/alpha", "")
    write(cfgdir, "dots/mid.txt", "")
    write(cfgdir, "dots/.hidden", "")
    write(cfgdir, "dots/skip.yml", "a: 1\n")
    write(cfgdir, "dots/skip.json", "{}")
    write(cfgdir, "dots/sub/inner", "")
    write(
        cfgdir,
        "dots/c.yaml",
        mod(
            actions=[
                {"type": "link", "source": "*", "destination": "~/", "hidden": True, "elevated": True}
            ]
        ),
    )
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    mods = [m for m in r.out_json()["modules"] if m["name"] == "dots"]
    assert mods[0]["actions"] == [
        {"type": "link", "source": f"{cfgdir}/dots/alpha", "destination": f"{home}/.alpha", "elevated": True},
        {"type": "link", "source": f"{cfgdir}/dots/mid.txt", "destination": f"{home}/.mid.txt", "elevated": True},
        {"type": "link", "source": f"{cfgdir}/dots/zeta", "destination": f"{home}/.zeta", "elevated": True},
    ]


def test_plan_wildcard_not_hidden_absolute_dest(rig, cfgdir):
    write(cfgdir, "m/b.conf", "")
    write(cfgdir, "m/a.conf", "")
    write(cfgdir, "m/c.json", mod(actions=[{"type": "copy", "source": "*", "destination": "/etc/app/"}]))
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    assert r.out_json()["modules"][0]["actions"] == [
        {"type": "copy", "source": f"{cfgdir}/m/a.conf", "destination": "/etc/app/a.conf", "elevated": False},
        {"type": "copy", "source": f"{cfgdir}/m/b.conf", "destination": "/etc/app/b.conf", "elevated": False},
    ]


def test_plan_wildcard_zero_matches(rig, cfgdir):
    write(cfgdir, "m/c.json", mod(actions=[{"type": "copy", "source": "*", "destination": "~/x/"}]))
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "m", "actions": []}]}


def test_plan_wildcard_between_other_actions(rig, cfgdir, home):
    write(cfgdir, "m/f1", "")
    write(cfgdir, "m/run.sh", "")
    write(
        cfgdir,
        "m/c.json",
        mod(
            actions=[
                {"type": "run", "source": "run.sh"},
                {"type": "copy", "source": "*", "destination": "~/d/"},
                {"type": "run", "source": "run.sh", "elevated": True},
            ]
        ),
    )
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    assert r.out_json()["modules"][0]["actions"] == [
        {"type": "run", "source": f"{cfgdir}/m/run.sh", "elevated": False},
        {"type": "copy", "source": f"{cfgdir}/m/f1", "destination": f"{home}/d/f1", "elevated": False},
        {"type": "copy", "source": f"{cfgdir}/m/run.sh", "destination": f"{home}/d/run.sh", "elevated": False},
        {"type": "run", "source": f"{cfgdir}/m/run.sh", "elevated": True},
    ]


def test_plan_missing_source_file(rig, cfgdir):
    write(
        cfgdir,
        "git/c.json",
        mod(actions=[{"type": "copy", "source": "missing.txt", "destination": "~/m"}]),
    )
    r = rig("plan", cfgdir)
    assert r.code == 1
    assert r.stdout.strip() == ""
    e = r.err_json()
    assert e["error"] == "file_not_found"
    d = json.dumps(e["details"]) if not isinstance(e["details"], str) else e["details"]
    assert "module 'git'" in d
    assert "missing source file 'missing.txt'" in d


def test_plan_validation_failed_matches_validate(rig, cfgdir):
    write(cfgdir, "a/c.yaml", mod())
    write(cfgdir, "b/c.yaml", 'version: "3"\n')
    write(cfgdir, "c/c.json", "{bad")
    v = rig("validate", cfgdir)
    assert v.code == 1
    r = rig("plan", cfgdir)
    assert r.code == 1
    assert r.stdout.strip() == ""
    e = r.err_json()
    assert e["error"] == "validation_failed"
    assert e["details"] == v.out_json()


def test_plan_parse_error_only_is_validation_failed(rig, cfgdir):
    write(cfgdir, "a/c.yaml", "key: [oops\n")
    r = rig("plan", cfgdir)
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "validation_failed"
    assert e["details"] == rig("validate", cfgdir).out_json()
    assert "parse error:" in json.dumps(e["details"])


def test_plan_no_configs_empty_dir(rig, cfgdir):
    r = rig("plan", cfgdir)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json()["error"] == "no_configs"


def test_plan_no_configs_only_unversioned(rig, cfgdir):
    write(cfgdir, "a/c.yaml", "foo: 1\n")
    write(cfgdir, "b/d.json", {"x": 1})
    r = rig("plan", cfgdir)
    assert r.code == 1
    assert r.err_json()["error"] == "no_configs"


# ---------------------------------------------------------------- flags


def _os_tree(cfgdir):
    write(cfgdir, "mac/c.json", mod(os={"name": "macos"}))
    write(cfgdir, "lin/c.json", mod(os={"name": "linux"}))
    write(cfgdir, "any/c.json", mod())


def _names(r):
    assert r.code == 0, r.stderr
    return [m["name"] for m in r.out_json()["modules"]]


def test_flag_no_os_includes_all(rig, cfgdir):
    _os_tree(cfgdir)
    assert _names(rig("plan", cfgdir)) == ["any", "lin", "mac"]


def test_flag_os_macos(rig, cfgdir):
    _os_tree(cfgdir)
    assert _names(rig("plan", cfgdir, "--os", "macos")) == ["any", "mac"]


def test_flag_os_linux(rig, cfgdir):
    _os_tree(cfgdir)
    assert _names(rig("plan", cfgdir, "--os", "linux")) == ["any", "lin"]


def test_flag_module_multiple_and_unknown(rig, cfgdir):
    _os_tree(cfgdir)
    assert _names(rig("plan", cfgdir, "--module", "mac", "nope", "lin")) == ["lin", "mac"]


def test_flag_module_and_os_intersection(rig, cfgdir):
    _os_tree(cfgdir)
    assert _names(rig("plan", cfgdir, "--os", "linux", "--module", "mac", "any")) == ["any"]


def test_flag_filters_exclude_all(rig, cfgdir):
    _os_tree(cfgdir)
    r = rig("plan", cfgdir, "--os", "linux", "--module", "mac")
    assert r.code == 0
    assert r.out_json() == {"modules": []}


def test_flag_unknown_module_only(rig, cfgdir):
    _os_tree(cfgdir)
    r = rig("plan", cfgdir, "--module", "ghost")
    assert r.code == 0
    assert r.out_json() == {"modules": []}


def test_flag_module_nested_name(rig, cfgdir):
    write(cfgdir, "tools/git/c.yaml", mod())
    write(cfgdir, "tools/c.yaml", mod())
    assert _names(rig("plan", cfgdir, "--module", "tools/git")) == ["tools/git"]


def test_plan_package_manager_in_actions(rig, cfgdir):
    write(
        cfgdir,
        "l/c.json",
        mod(os={"name": "linux", "package_manager": "apt", "packages": ["vim", "curl"], "applications": ["code"]}),
    )
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    assert r.out_json()["modules"][0]["actions"] == [
        {"type": "install_package", "manager": "apt", "package": "curl"},
        {"type": "install_package", "manager": "apt", "package": "vim"},
        {"type": "install_application", "manager": "apt", "application": "code"},
    ]
