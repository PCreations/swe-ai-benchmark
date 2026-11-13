from conftest import write


def mod(name, cfg, os_name=None, pm=None, packages=None, apps=None, actions=""):
    lines = ['version: "1"', 'schema: "module"']
    if os_name:
        lines.append("os:")
        lines.append(f"  name: {os_name}")
        if pm:
            lines.append(f"  package_manager: {pm}")
        if packages is not None:
            lines.append("  packages: [" + ", ".join(packages) + "]")
        if apps is not None:
            lines.append("  applications: [" + ", ".join(apps) + "]")
    text = "\n".join(lines) + "\n"
    if actions:
        text += "actions:\n" + actions
    write(cfg, f"{name}/config.yaml", text)


def names(plan):
    return [m["name"] for m in plan["modules"]]


def test_full_plan_example(rig, cfg, home):
    mod("git", cfg, "macos", "brew", ["wget", "coreutils"], ["firefox", "chrome"],
        actions=(
            "  - type: link\n    source: gitconfig\n    destination: ~/.gitconfig\n"
            "  - type: copy\n    source: logo.png\n    destination: ~/config/logo.png\n"
            "  - type: run\n    source: setup.sh\n    destination: ~/ignored\n    elevated: true\n"
        ))
    for f in ["gitconfig", "logo.png", "setup.sh"]:
        write(cfg, f"git/{f}", "x")
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    g = cfg / "git"
    assert r.out_json() == {
        "modules": [
            {
                "name": "git",
                "actions": [
                    {"type": "install_package", "manager": "brew", "package": "coreutils"},
                    {"type": "install_package", "manager": "brew", "package": "wget"},
                    {"type": "install_application", "manager": "brew", "application": "chrome"},
                    {"type": "install_application", "manager": "brew", "application": "firefox"},
                    {"type": "link", "source": str(g / "gitconfig"),
                     "destination": f"{home}/.gitconfig", "elevated": False},
                    {"type": "copy", "source": str(g / "logo.png"),
                     "destination": f"{home}/config/logo.png", "elevated": False},
                    {"type": "run", "source": str(g / "setup.sh"), "elevated": True},
                ],
            }
        ]
    }


def test_file_actions_keep_config_order(rig, cfg, home):
    mod("m", cfg, actions=(
        "  - type: run\n    source: z.sh\n"
        "  - type: copy\n    source: b\n    destination: /opt/b\n"
        "  - type: link\n    source: a\n    destination: ~/a\n"
    ))
    for f in ["z.sh", "a", "b"]:
        write(cfg, f"m/{f}", "")
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["run", "copy", "link"]
    assert acts[1]["destination"] == "/opt/b"
    assert acts[2]["destination"] == f"{home}/a"


def test_modules_sorted_and_nested_names(rig, cfg):
    mod("zsh", cfg)
    mod("tools/vim", cfg)
    mod("alpha", cfg)
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    p = r.out_json()
    assert names(p) == ["alpha", "tools/vim", "zsh"]
    for m in p["modules"]:
        assert m["actions"] == []


def test_root_level_config_not_a_module(rig, cfg):
    write(cfg, "root.yaml", 'version: "1"\nschema: "module"\n')
    mod("git", cfg)
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["git"]


def test_hidden_modifier(rig, cfg, home):
    mod("m", cfg, actions=(
        "  - type: link\n    source: vimrc\n    destination: ~/vimrc\n    hidden: true\n"
        "  - type: link\n    source: bashrc\n    destination: ~/.bashrc\n    hidden: true\n"
        "  - type: copy\n    source: plain\n    destination: /etc/x/plain\n    hidden: false\n"
    ))
    for f in ["vimrc", "bashrc", "plain"]:
        write(cfg, f"m/{f}", "")
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["destination"] for a in acts] == [
        f"{home}/.vimrc", f"{home}/.bashrc", "/etc/x/plain"]


def test_wildcard_expansion(rig, cfg, home):
    mod("dots", cfg, actions=(
        '  - type: link\n    source: "*"\n    destination: ~/conf/\n    elevated: true\n'
    ))
    write(cfg, "dots/zeta", "")
    write(cfg, "dots/alpha.sh", "")
    write(cfg, "dots/mid.txt", "")
    write(cfg, "dots/.hidden", "")
    write(cfg, "dots/extra.json", "{}")
    write(cfg, "dots/extra.yml", "a: 1\n")
    write(cfg, "dots/subdir/inner", "")
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    d = cfg / "dots"
    assert r.out_json()["modules"] == [{
        "name": "dots",
        "actions": [
            {"type": "link", "source": str(d / f), "destination": f"{home}/conf/{f}",
             "elevated": True}
            for f in ["alpha.sh", "mid.txt", "zeta"]
        ],
    }]


def test_wildcard_with_hidden(rig, cfg, home):
    mod("dots", cfg, actions=(
        '  - type: copy\n    source: "*"\n    destination: /srv/\n    hidden: true\n'
    ))
    write(cfg, "dots/bashrc", "")
    write(cfg, "dots/profile", "")
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["destination"] for a in acts] == ["/srv/.bashrc", "/srv/.profile"]
    assert [a["source"] for a in acts] == [
        str(cfg / "dots" / "bashrc"), str(cfg / "dots" / "profile")]


def test_wildcard_zero_matches(rig, cfg):
    mod("empty", cfg, actions='  - type: link\n    source: "*"\n    destination: ~/x/\n')
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "empty", "actions": []}]}


def test_file_not_found(rig, cfg):
    mod("git", cfg, actions=(
        "  - type: link\n    source: missing.txt\n    destination: ~/m\n"
    ))
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.stdout.strip() == ""
    e = r.err_json()
    assert e["error"] == "file_not_found"
    assert "module 'git'" in e["details"]
    assert "missing source file 'missing.txt'" in e["details"]


def test_file_not_found_run(rig, cfg):
    mod("setup", cfg, actions="  - type: run\n    source: install.sh\n")
    r = rig("plan", cfg)
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "file_not_found"
    assert "module 'setup'" in e["details"]
    assert "install.sh" in e["details"]


def test_validation_failed_matches_validate(rig, cfg):
    mod("good", cfg)
    write(cfg, "bad/config.yaml", 'version: 1\nschema: "module"\n')
    write(cfg, "broken/x.json", "{oops")
    v = rig("validate", cfg)
    assert v.code == 1
    p = rig("plan", cfg)
    assert p.code == 1
    assert p.stdout.strip() == ""
    e = p.err_json()
    assert e["error"] == "validation_failed"
    assert e["details"] == v.out_json()


def test_validation_failed_on_parse_error_only(rig, cfg):
    write(cfg, "x/bad.yaml", "key: [unclosed\n")
    p = rig("plan", cfg)
    assert p.code == 1
    e = p.err_json()
    assert e["error"] == "validation_failed"
    assert e["details"]["valid"] is False
    assert [f["path"] for f in e["details"]["files"]] == ["x/bad.yaml"]


def test_no_configs_empty_dir(rig, cfg):
    p = rig("plan", cfg)
    assert p.code == 1
    assert p.err_json()["error"] == "no_configs"


def test_no_configs_only_unversioned(rig, cfg):
    write(cfg, "a/foo.yaml", "name: x\n")
    write(cfg, "b/bar.json", '{"a": 1}')
    p = rig("plan", cfg)
    assert p.code == 1
    assert p.err_json()["error"] == "no_configs"


def test_os_filter(rig, cfg):
    mod("mac", cfg, "macos")
    mod("lin", cfg, "linux")
    mod("any", cfg)
    r = rig("plan", cfg, "--os", "linux")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["any", "lin"]
    r = rig("plan", cfg, "--os", "macos")
    assert names(r.out_json()) == ["any", "mac"]
    r = rig("plan", cfg)
    assert names(r.out_json()) == ["any", "lin", "mac"]


def test_module_filter(rig, cfg):
    mod("a", cfg)
    mod("b", cfg)
    mod("c/d", cfg)
    r = rig("plan", cfg, "--module", "c/d", "a", "nope")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["a", "c/d"]


def test_module_and_os_intersection(rig, cfg):
    mod("mac", cfg, "macos")
    mod("lin", cfg, "linux")
    mod("any", cfg)
    r = rig("plan", cfg, "--os", "linux", "--module", "mac", "any")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["any"]


def test_filters_exclude_all(rig, cfg):
    mod("mac", cfg, "macos")
    r = rig("plan", cfg, "--os", "linux")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}
    r = rig("plan", cfg, "--module", "unknown")
    assert r.code == 0
    assert r.out_json() == {"modules": []}


def test_packages_use_declared_manager(rig, cfg):
    mod("srv", cfg, "linux", "yum", ["vim", "curl"])
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    assert r.out_json()["modules"][0]["actions"] == [
        {"type": "install_package", "manager": "yum", "package": "curl"},
        {"type": "install_package", "manager": "yum", "package": "vim"},
    ]


def test_plan_ignores_non_config_files(rig, cfg):
    mod("m", cfg)
    write(cfg, "m/settings.yaml", "foo: bar\n")
    write(cfg, ".git/config.yaml", "version: 7\n")
    r = rig("plan", cfg)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "m", "actions": []}]}


def test_plan_deterministic(rig, cfg):
    mod("b", cfg, "linux", "apt", ["z", "a", "m"])
    mod("a", cfg)
    r1 = rig("plan", cfg)
    r2 = rig("plan", cfg)
    assert r1.code == 0
    assert r1.out_json() == r2.out_json()
