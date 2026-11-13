import json
import os

import pytest


def rp(p):
    return os.path.realpath(str(p))


def errors_text(entry):
    return json.dumps(entry.get("errors", []))


GIT_MODULE = """\
version: "1"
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
  - type: run
    source: setup.sh
    destination: ~/ignored
    elevated: true
"""


def make_git(tree):
    tree("git/config.yaml", GIT_MODULE)
    tree("git/gitconfig", "[user]\n")
    tree("git/setup.sh", "echo hi\n")


# ---------------------------------------------------------------- validate


def test_validate_valid_single(tree, run):
    make_git(tree)
    r = run("validate", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "git/config.yaml", "valid": True}],
    }


def test_validate_sorted_and_ignores_nonversioned(tree, run):
    tree("zeta/m.yml", 'version: "1"\nschema: "module"\n')
    tree("alpha/m.json", {"version": "1", "schema": "module"})
    tree("alpha/other.yaml", "foo: bar\n")
    tree("notes.txt", "version: 1\n")
    tree(".git/config.yaml", 'version: "1"\nschema: "bogus"\n')
    r = run("validate", tree.base)
    assert r.code == 0, r.stdout + r.stderr
    out = r.out_json()
    assert out["valid"] is True
    assert [f["path"] for f in out["files"]] == ["alpha/m.json", "zeta/m.yml"]
    for f in out["files"]:
        assert f["valid"] is True
        assert "errors" not in f


def test_validate_invalid_reports_errors(tree, run):
    tree("a/m.yaml", 'version: "1"\nschema: "module"\n')
    tree("b/m.yaml", 'version: "2"\nschema: "module"\n')
    r = run("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    files = {f["path"]: f for f in out["files"]}
    assert files["a/m.yaml"]["valid"] is True
    assert "errors" not in files["a/m.yaml"]
    assert files["b/m.yaml"]["valid"] is False
    assert files["b/m.yaml"]["errors"]
    assert "unsupported version '2'" in errors_text(files["b/m.yaml"])


def test_validate_version_not_string(tree, run):
    tree("a/m.yaml", 'version: 1\nschema: "module"\n')
    r = run("validate", tree.base)
    assert r.code == 1
    assert "version: must be a string" in errors_text(r.out_json()["files"][0])


def test_validate_parse_error(tree, run):
    tree("a/bad.json", '{"version": "1", ')
    r = run("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    assert out["files"][0]["path"] == "a/bad.json"
    assert out["files"][0]["valid"] is False
    errs = out["files"][0]["errors"]
    assert len(errs) == 1
    assert "parse error:" in json.dumps(errs)


def test_validate_yaml_parse_error(tree, run):
    tree("a/bad.yaml", "version: [unclosed\n  - : :\n")
    r = run("validate", tree.base)
    assert r.code == 1
    assert "parse error:" in errors_text(r.out_json()["files"][0])


def test_validate_bad_version_and_missing_schema_both_reported(tree, run):
    tree("a/m.yaml", 'version: "9"\n')
    r = run("validate", tree.base)
    assert r.code == 1
    errs = r.out_json()["files"][0]["errors"]
    assert len(errs) >= 2
    text = json.dumps(errs)
    assert "unsupported version '9'" in text
    assert "schema" in text
    assert text.index("version") < text.index("schema")


@pytest.mark.parametrize(
    "body",
    [
        'version: "1"\nschema: "unknown"\n',
        'version: "1"\nschema: 5\n',
        'version: "1"\nschema: "module"\nos: "macos"\n',
        'version: "1"\nschema: "module"\nos:\n  package_manager: brew\n',
        'version: "1"\nschema: "module"\nos:\n  name: windows\n',
        'version: "1"\nschema: "module"\nos:\n  name: linux\n  packages: [git]\n',
        'version: "1"\nschema: "module"\nos:\n  name: linux\n  package_manager: pacman\n  packages: [git]\n',
        'version: "1"\nschema: "module"\nos:\n  name: linux\n  package_manager: apt\n  packages: git\n',
        'version: "1"\nschema: "module"\nos:\n  name: linux\n  package_manager: apt\n  packages: [""]\n',
        'version: "1"\nschema: "module"\nos:\n  name: linux\n  package_manager: apt\n  applications: [3]\n',
        'version: "1"\nschema: "module"\nactions: "x"\n',
        'version: "1"\nschema: "module"\nactions: ["x"]\n',
        'version: "1"\nschema: "module"\nactions:\n  - source: f\n    destination: /x\n',
        'version: "1"\nschema: "module"\nactions:\n  - type: move\n    source: f\n    destination: /x\n',
        'version: "1"\nschema: "module"\nactions:\n  - type: link\n    destination: /x\n',
        'version: "1"\nschema: "module"\nactions:\n  - type: link\n    source: ""\n    destination: /x\n',
        'version: "1"\nschema: "module"\nactions:\n  - type: link\n    source: /etc/f\n    destination: /x\n',
        'version: "1"\nschema: "module"\nactions:\n  - type: link\n    source: f\n',
        'version: "1"\nschema: "module"\nactions:\n  - type: copy\n    source: f\n    destination: rel/path\n',
        'version: "1"\nschema: "module"\nactions:\n  - type: copy\n    source: "*"\n    destination: ~/dir\n',
        'version: "1"\nschema: "module"\nactions:\n  - type: copy\n    source: f\n    destination: /x\n    hidden: "yes"\n',
        'version: "1"\nschema: "module"\nactions:\n  - type: copy\n    source: f\n    destination: /x\n    elevated: 1\n',
        'version: "1"\nschema: "module"\nactions:\n  - type: run\n    source: f\n    destination: relative\n',
    ],
)
def test_validate_field_errors(tree, run, body):
    tree("m/config.yaml", body)
    tree("m/f", "x")
    r = run("validate", tree.base)
    assert r.code == 1, body
    out = r.out_json()
    assert out["valid"] is False
    f = out["files"][0]
    assert f["path"] == "m/config.yaml"
    assert f["valid"] is False
    assert isinstance(f["errors"], list) and f["errors"]


def test_validate_os_without_packages_needs_no_manager(tree, run):
    tree("m/config.yaml", 'version: "1"\nschema: "module"\nos:\n  name: linux\n')
    r = run("validate", tree.base)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


def test_validate_run_without_destination_ok(tree, run):
    tree("m/config.yaml", 'version: "1"\nschema: "module"\nactions:\n  - type: run\n    source: s.sh\n')
    tree("m/s.sh", "")
    r = run("validate", tree.base)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


def test_validate_duplicate_module_schema(tree, run):
    tree("tools/a.yaml", 'version: "1"\nschema: "module"\n')
    tree("tools/b.json", {"version": "1", "schema": "module"})
    r = run("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    assert "duplicate 'module' schema in 'tools'" in json.dumps(out)


def test_validate_nested_duplicate_module_name(tree, run):
    tree("a/b/x.yaml", 'version: "1"\nschema: "module"\n')
    tree("a/b/y.yaml", 'version: "1"\nschema: "module"\n')
    r = run("validate", tree.base)
    assert r.code == 1
    assert "duplicate 'module' schema in 'a/b'" in r.stdout


def test_validate_nested_path_uses_slash(tree, run):
    tree("a/b/x.yaml", 'version: "1"\nschema: "module"\n')
    r = run("validate", tree.base)
    assert r.code == 0
    assert r.out_json()["files"] == [{"path": "a/b/x.yaml", "valid": True}]


# ---------------------------------------------------------------- plan


def test_plan_full_ordering(tree, run, home):
    make_git(tree)
    r = run("plan", tree.base)
    assert r.code == 0, r.stderr
    out = r.out_json()
    assert [m["name"] for m in out["modules"]] == ["git"]
    acts = out["modules"][0]["actions"]
    assert acts[:4] == [
        {"type": "install_package", "manager": "brew", "package": "coreutils"},
        {"type": "install_package", "manager": "brew", "package": "zsh"},
        {"type": "install_application", "manager": "brew", "application": "firefox"},
        {"type": "install_application", "manager": "brew", "application": "slack"},
    ]
    link, runact = acts[4], acts[5]
    assert len(acts) == 6
    assert set(link) == {"type", "source", "destination", "elevated"}
    assert link["type"] == "link"
    assert os.path.isabs(link["source"])
    assert rp(link["source"]) == rp(tree.base / "git" / "gitconfig")
    assert link["destination"] == str(home / ".gitconfig")
    assert link["elevated"] is False
    assert set(runact) == {"type", "source", "elevated"}
    assert runact["type"] == "run"
    assert rp(runact["source"]) == rp(tree.base / "git" / "setup.sh")
    assert runact["elevated"] is True


def test_plan_file_actions_config_order(tree, run, home):
    tree(
        "m/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        "  - type: run\n    source: z.sh\n"
        "  - type: copy\n    source: b.txt\n    destination: /opt/b.txt\n"
        "  - type: link\n    source: a.txt\n    destination: ~/a.txt\n",
    )
    for n in ("z.sh", "b.txt", "a.txt"):
        tree("m/" + n, "")
    r = run("plan", tree.base)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["run", "copy", "link"]
    assert acts[1]["destination"] == "/opt/b.txt"
    assert acts[2]["destination"] == str(home / "a.txt")


def test_plan_modules_sorted_and_root_excluded(tree, run):
    tree("zz/c.yaml", 'version: "1"\nschema: "module"\n')
    tree("aa/c.yaml", 'version: "1"\nschema: "module"\n')
    tree("mm/sub/c.yaml", 'version: "1"\nschema: "module"\n')
    tree("root.yaml", 'version: "1"\nschema: "module"\n')
    r = run("plan", tree.base)
    assert r.code == 0, r.stderr
    out = r.out_json()
    assert [m["name"] for m in out["modules"]] == ["aa", "mm/sub", "zz"]
    for m in out["modules"]:
        assert m["actions"] == []


def test_plan_wildcard_expansion(tree, run, home):
    tree(
        "dots/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        '  - type: copy\n    source: "*"\n    destination: ~/conf/\n',
    )
    tree("dots/b.txt", "")
    tree("dots/a.png", "")
    tree("dots/.hidden", "")
    tree("dots/x.json", "{}")
    tree("dots/y.yml", "a: 1\n")
    tree("dots/sub/inner.txt", "")
    r = run("plan", tree.base)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["type"] for a in acts] == ["copy", "copy"]
    assert [rp(a["source"]) for a in acts] == [
        rp(tree.base / "dots" / "a.png"),
        rp(tree.base / "dots" / "b.txt"),
    ]
    assert [a["destination"] for a in acts] == [
        str(home / "conf" / "a.png"),
        str(home / "conf" / "b.txt"),
    ]
    assert all(a["elevated"] is False for a in acts)


def test_plan_wildcard_hidden(tree, run, home):
    tree(
        "dots/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        '  - type: link\n    source: "*"\n    destination: /etc/x/\n    hidden: true\n    elevated: true\n',
    )
    tree("dots/bashrc", "")
    tree("dots/vimrc", "")
    r = run("plan", tree.base)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["destination"] for a in acts] == ["/etc/x/.bashrc", "/etc/x/.vimrc"]
    assert all(a["elevated"] is True and a["type"] == "link" for a in acts)


def test_plan_wildcard_zero_matches(tree, run):
    tree(
        "empty/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        '  - type: copy\n    source: "*"\n    destination: ~/d/\n',
    )
    r = run("plan", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "empty", "actions": []}]}


def test_plan_hidden_non_wildcard(tree, run, home):
    tree(
        "m/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        "  - type: link\n    source: zshrc\n    destination: ~/zshrc\n    hidden: true\n"
        "  - type: link\n    source: vimrc\n    destination: ~/.vimrc\n    hidden: true\n",
    )
    tree("m/zshrc", "")
    tree("m/vimrc", "")
    r = run("plan", tree.base)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert acts[0]["destination"] == str(home / ".zshrc")
    assert acts[1]["destination"] == str(home / ".vimrc")


def test_plan_nested_source(tree, run):
    tree(
        "m/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        "  - type: copy\n    source: files/a.conf\n    destination: /etc/a.conf\n",
    )
    tree("m/files/a.conf", "")
    r = run("plan", tree.base)
    assert r.code == 0, r.stderr
    a = r.out_json()["modules"][0]["actions"][0]
    assert rp(a["source"]) == rp(tree.base / "m" / "files" / "a.conf")


def test_plan_file_not_found(tree, run):
    tree(
        "git/c.yaml",
        'version: "1"\nschema: "module"\nactions:\n'
        "  - type: link\n    source: missing.txt\n    destination: ~/x\n",
    )
    r = run("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "file_not_found"
    assert "module 'git'" in err["details"]
    assert "missing source file 'missing.txt'" in err["details"]


def test_plan_validation_failed_matches_validate(tree, run):
    tree("a/c.yaml", 'version: "1"\nschema: "module"\n')
    tree("b/c.yaml", 'version: "1"\nschema: "nope"\n')
    tree("c/bad.json", "{oops")
    v = run("validate", tree.base)
    p = run("plan", tree.base)
    assert v.code == 1 and p.code == 1
    err = p.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == v.out_json()


def test_plan_parse_error_only_is_validation_failed(tree, run):
    tree("bad.yaml", "key: [1, 2\n")
    p = run("plan", tree.base)
    assert p.code == 1
    err = p.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"]["valid"] is False


def test_plan_no_configs(tree, run):
    tree("readme.yaml", "title: hi\n")
    tree("x.txt", "hello")
    p = run("plan", tree.base)
    assert p.code == 1
    assert p.err_json()["error"] == "no_configs"


def test_plan_no_configs_empty_dir(tree, run):
    p = run("plan", tree.base)
    assert p.code == 1
    assert p.err_json()["error"] == "no_configs"


def _os_tree(tree):
    tree("mac/c.yaml", 'version: "1"\nschema: "module"\nos:\n  name: macos\n')
    tree("lin/c.yaml", 'version: "1"\nschema: "module"\nos:\n  name: linux\n')
    tree("any/c.yaml", 'version: "1"\nschema: "module"\n')


def names(r):
    assert r.code == 0, r.stderr
    return [m["name"] for m in r.out_json()["modules"]]


def test_plan_no_filter(tree, run):
    _os_tree(tree)
    assert names(run("plan", tree.base)) == ["any", "lin", "mac"]


def test_plan_os_filter(tree, run):
    _os_tree(tree)
    assert names(run("plan", tree.base, "--os", "linux")) == ["any", "lin"]
    assert names(run("plan", tree.base, "--os", "macos")) == ["any", "mac"]


def test_plan_module_filter(tree, run):
    _os_tree(tree)
    assert names(run("plan", tree.base, "--module", "mac", "lin", "ghost")) == [
        "lin",
        "mac",
    ]


def test_plan_module_and_os_intersection(tree, run):
    _os_tree(tree)
    assert names(run("plan", tree.base, "--os", "linux", "--module", "mac", "any")) == [
        "any"
    ]


def test_plan_filters_exclude_all(tree, run):
    _os_tree(tree)
    r = run("plan", tree.base, "--os", "linux", "--module", "mac")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}


def test_plan_json_config(tree, run):
    tree(
        "j/c.json",
        {
            "version": "1",
            "schema": "module",
            "os": {"name": "linux", "package_manager": "apt", "packages": ["git"]},
        },
    )
    r = run("plan", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "modules": [
            {
                "name": "j",
                "actions": [
                    {"type": "install_package", "manager": "apt", "package": "git"}
                ],
            }
        ]
    }


def test_plan_deterministic(tree, run):
    make_git(tree)
    _os_tree(tree)
    a = run("plan", tree.base)
    b = run("plan", tree.base)
    assert a.code == 0
    assert a.stdout == b.stdout
