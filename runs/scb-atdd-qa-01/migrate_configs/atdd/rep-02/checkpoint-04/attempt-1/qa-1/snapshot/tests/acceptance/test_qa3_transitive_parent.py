"""QA round 3: rule_order_with_inheritance.

QA's actual output started with an event for ``inheritance/default.json``
(``alpha_merge_env``) followed by the child ``inheritance/json/order_app.json``.
As established in rounds 1-2, a config that serves as a parent (directly or
further up the inheritance chain) of a config in the target directory is only
an inheritance source: it is not migrated on its own and emits no event.

The current code only detects parents referenced *directly* by files of the
target directory, so a target file reached through an intermediate parent
that lives outside the target directory ("Parent configs can be located
outside the target directory") is migrated on its own.
"""

import json

from test_checkpoint3 import assert_ok, ev, events, jdump, run, setup


def test_qa3_rule_order_with_inheritance_parent_reached_via_outside_parent(tmp_path):
    # Declared in non-lexicographic order: rules run alpha_* then beta_*.
    rules = {
        "beta_set_region": {"type": "replace_value", "key": "env.region", "value": "us"},
        "alpha_merge_env": {"type": "merge_data", "data": {"env": {"region": "eu"}}},
    }
    default_text = jdump({"env": {"name": "default", "tier": "free"}})
    files = {
        "inheritance/default.json": default_text,
        # configs/inheritance/json -> tmp/shared/order_base.json
        "inheritance/json/order_app.json": jdump(
            {"extends": "../../../shared/order_base.json", "app": "x"}),
    }
    base_text = jdump({"extends": "../configs/inheritance/default.json",
                       "env": {"name": "base"}})
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}},
                                    outside={"order_base.json": base_text})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/json/order_app.json", ["alpha_merge_env", "beta_set_region"]),
    ]
    assert json.loads((target / "inheritance/json/order_app.json").read_text()) == {
        "app": "x", "env": {"name": "base", "tier": "free", "region": "us"}}
    assert (target / "inheritance/default.json").read_text() == default_text
    assert (tmp_path / "shared/order_base.json").read_text() == base_text
