"""QA round 2 (checkpoint 5) acceptance tests.

inheritance_validation_failure: QA's actual output was
``[app.yaml require_timeout failure, <second event for inheritance/...>]``.
The program validated the inheritance *parent* (base.yaml) as well as the
child.  A config that is an inheritance parent of another config is a base:
it is consumed for merging and never migrated or reported itself (Example 8
only reports app.yaml).  Validation runs against the merged configs that are
going to be migrated, so a base is not validated on its own; only the child
(with parent data merged in) is.  Expected: a single ``validation_failed``
event for the child, exit 1, no file changes.
"""
import json

from conftest import run_migrate, write_rules, write_tree


def snapshot(base):
    return {p.relative_to(base).as_posix(): p.read_bytes()
            for p in sorted(base.rglob("*")) if p.is_file()}


def failed(file, rule, error):
    return {"event": "validation_failed", "file": file, "rule": rule, "error": error}


REQUIRE_TIMEOUT = {"require_timeout": {"type": "require_keys", "scope": "validation",
                                       "keys": ["timeout"]}}


def test_inheritance_validation_failure_nested_dir_with_config_in_target(workspace):
    """QA layout: scenario files under inheritance/, inheritance config inside it."""
    tmp, configs = workspace
    write_tree(configs, {
        "inheritance/inheritance.json": json.dumps({"yaml": {"pattern": "extends"}}),
        "inheritance/base.yaml": "region: eu\n",
        "inheritance/app.yaml": "extends: base.yaml\nenvironment: production\n",
    })
    rules = write_rules(tmp / "rules.json", REQUIRE_TIMEOUT)
    before = snapshot(configs)

    r = run_migrate(rules, configs, "--inheritance",
                    configs / "inheritance" / "inheritance.json")

    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.events == [failed("inheritance/app.yaml", "require_timeout",
                               "missing required key: timeout")]
    assert snapshot(configs) == before


def test_inheritance_validation_failure_base_not_validated(workspace):
    tmp, configs = workspace
    write_tree(configs, {
        "base.yaml": "region: eu\n",
        "app.yaml": "extends: base.yaml\nenvironment: production\n",
    })
    inh = tmp / "inheritance.json"
    inh.write_text(json.dumps({"yaml": {"pattern": "extends"}}), encoding="utf-8")
    rules = write_rules(tmp / "rules.json", REQUIRE_TIMEOUT)
    before = snapshot(configs)

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.events == [failed("app.yaml", "require_timeout",
                               "missing required key: timeout")]
    assert snapshot(configs) == before


def test_inheritance_validation_transitive_bases_not_validated(workspace):
    tmp, configs = workspace
    write_tree(configs, {
        "root.yaml": "region: eu\n",
        "mid.yaml": "extends: root.yaml\nlevel: mid\n",
        "app.yaml": "extends: mid.yaml\nenvironment: production\n",
        "other.yaml": "environment: staging\n",
    })
    inh = tmp / "inheritance.json"
    inh.write_text(json.dumps({"yaml": {"pattern": "extends"}}), encoding="utf-8")
    rules = write_rules(tmp / "rules.json", REQUIRE_TIMEOUT)

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.events == [
        failed("app.yaml", "require_timeout", "missing required key: timeout"),
        failed("other.yaml", "require_timeout", "missing required key: timeout"),
    ]
