"""QA round 1 (checkpoint 3 regression rule_order_with_inheritance).

QA's output showed ``inheritance/default.json`` migrated on its own, i.e. it
was not recognised as a parent of ``order_app.json``.  A directive whose value
is a list of parents was ignored entirely; each listed parent is now merged
(later parents override earlier ones, the child overrides all) and every
listed parent is an inheritance source only.
"""

import json

from test_checkpoint3 import assert_ok, ev, events, jdump, run, setup


def test_qa1_list_extends_parents_not_migrated(tmp_path):
    rules = {
        "beta_set_region": {"type": "replace_value", "key": "env.region", "value": "us"},
        "alpha_merge_env": {"type": "merge_data", "data": {"env": {"region": "eu"}}},
    }
    default_text = jdump({"env": {"name": "default", "tier": "free"}, "debug": False})
    base_text = jdump({"env": {"name": "base"}, "debug": True})
    files = {
        "inheritance/default.json": default_text,
        "inheritance/json/base.json": base_text,
        "inheritance/json/order_app.json": jdump(
            {"extends": ["../default.json", "base.json"], "app": "x"}),
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/json/order_app.json", ["alpha_merge_env", "beta_set_region"]),
    ]
    assert json.loads((target / "inheritance/json/order_app.json").read_text()) == {
        "app": "x", "env": {"name": "base", "tier": "free", "region": "us"},
        "debug": True}
    assert (target / "inheritance/default.json").read_text() == default_text
    assert (target / "inheritance/json/base.json").read_text() == base_text
