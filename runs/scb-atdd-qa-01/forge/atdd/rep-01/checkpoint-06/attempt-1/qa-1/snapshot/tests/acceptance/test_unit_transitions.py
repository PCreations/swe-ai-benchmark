"""Acceptance tests for unit capabilities, reserved_capacity, activate/deactivate
and the cluster-wide capability ledger."""
import json
import subprocess
import sys

import pytest

from conftest import FORGE, Result

MISSING_UUID = "00000000-0000-4000-8000-000000000000"


@pytest.fixture
def cli(tmp_path):
    data_dir = tmp_path / "data"

    def run(*args, stdin=None):
        if stdin is not None and not isinstance(stdin, str):
            stdin = json.dumps(stdin)
        proc = subprocess.run(
            [sys.executable, str(FORGE), "--data-dir", str(data_dir), *args],
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(tmp_path),
        )
        return Result(proc)

    return run


def assert_error(res, category):
    assert res.code == 1, res
    assert isinstance(res.json, dict), res
    assert res.json.get("error") == category, res


def payload(**overrides):
    p = {"category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4}
    p.update(overrides)
    return p


def mk(cli, **overrides):
    res = cli("unit", "create", stdin=payload(**overrides))
    assert res.code == 0, res
    return res.json


def ok(res):
    assert res.code == 0, res
    return res.json


def get(cli, uid):
    return ok(cli("unit", "get", uid))


def ledger(cli):
    body = ok(cli("ledger", "capabilities"))
    assert isinstance(body, list), body
    assert all(isinstance(c, str) for c in body), body
    assert len(body) == len(set(body)), body
    return set(body)


# ---------------------------------------------------------------- create / fields

def test_create_without_capabilities_defaults(cli):
    u = mk(cli)
    assert u["capabilities"] == []
    assert u["reserved_capacity"] == 0
    assert u["status"] == "active"


def test_create_with_capabilities_sorted(cli):
    u = mk(cli, capabilities=["zeta", "alpha", "Mid", "beta"])
    assert u["capabilities"] == ["Mid", "alpha", "beta", "zeta"]
    assert u["reserved_capacity"] == 0


def test_create_empty_capabilities(cli):
    u = mk(cli, capabilities=[])
    assert u["capabilities"] == []


def test_capabilities_present_in_get_and_list(cli):
    u = mk(cli, capabilities=["b", "a"])
    g = get(cli, u["uuid"])
    assert g["capabilities"] == ["a", "b"]
    assert g["reserved_capacity"] == 0
    lst = ok(cli("unit", "list"))
    assert len(lst) == 1
    assert lst[0]["capabilities"] == ["a", "b"]
    assert lst[0]["reserved_capacity"] == 0


@pytest.mark.parametrize(
    "bad",
    ["fast", 5, {"a": 1}, [1], ["ok", 2], [None], [["x"]], True, None],
    ids=["string", "int", "object", "int-item", "mixed", "null-item", "nested", "bool", "null"],
)
def test_create_invalid_capabilities_validation_error(cli, bad):
    res = cli("unit", "create", stdin=payload(capabilities=bad))
    assert_error(res, "validation_error")
    assert ok(cli("unit", "list")) == []


# ---------------------------------------------------------------- deactivate

def test_deactivate_returns_updated_unit(cli):
    u = mk(cli, capacity=7, capabilities=["y", "x"])
    body = ok(cli("unit", "deactivate", u["uuid"]))
    assert isinstance(body, dict)
    assert body["uuid"] == u["uuid"]
    assert body["status"] == "inactive"
    assert body["reserved_capacity"] == 7
    assert body["capacity"] == 7
    assert body["capabilities"] == ["x", "y"]
    for k in ("category", "manufacturer", "host", "parent_uuid", "module_uuids", "created_at"):
        assert body[k] == u[k]


def test_deactivate_persists(cli):
    u = mk(cli, capacity=3)
    ok(cli("unit", "deactivate", u["uuid"]))
    g = get(cli, u["uuid"])
    assert g["status"] == "inactive"
    assert g["reserved_capacity"] == 3
    lst = ok(cli("unit", "list"))
    assert lst[0]["status"] == "inactive"
    assert lst[0]["reserved_capacity"] == 3


def test_deactivate_capacity_zero(cli):
    u = mk(cli, capacity=0)
    body = ok(cli("unit", "deactivate", u["uuid"]))
    assert body["status"] == "inactive"
    assert body["reserved_capacity"] == 0


def test_deactivate_only_affects_target(cli):
    a = mk(cli, capacity=2)
    b = mk(cli, capacity=5, host="h2")
    ok(cli("unit", "deactivate", a["uuid"]))
    gb = get(cli, b["uuid"])
    assert gb["status"] == "active"
    assert gb["reserved_capacity"] == 0


def test_deactivate_inactive_is_invalid_transition(cli):
    u = mk(cli, capacity=4)
    ok(cli("unit", "deactivate", u["uuid"]))
    res = cli("unit", "deactivate", u["uuid"])
    assert_error(res, "invalid_transition")
    g = get(cli, u["uuid"])
    assert g["status"] == "inactive"
    assert g["reserved_capacity"] == 4


def test_deactivate_missing_not_found(cli):
    mk(cli)
    assert_error(cli("unit", "deactivate", MISSING_UUID), "not_found")


def test_deactivate_missing_on_empty_store_not_found(cli):
    assert_error(cli("unit", "deactivate", MISSING_UUID), "not_found")


# ---------------------------------------------------------------- activate

def test_activate_active_is_invalid_transition(cli):
    u = mk(cli)
    res = cli("unit", "activate", u["uuid"])
    assert_error(res, "invalid_transition")
    g = get(cli, u["uuid"])
    assert g["status"] == "active"
    assert g["reserved_capacity"] == 0


def test_activate_after_deactivate(cli):
    u = mk(cli, capacity=6, capabilities=["c", "a"])
    ok(cli("unit", "deactivate", u["uuid"]))
    body = ok(cli("unit", "activate", u["uuid"]))
    assert body["uuid"] == u["uuid"]
    assert body["status"] == "active"
    assert body["reserved_capacity"] == 0
    assert body["capacity"] == 6
    assert body["capabilities"] == ["a", "c"]
    g = get(cli, u["uuid"])
    assert g == body
    assert g == u


def test_activate_missing_not_found(cli):
    assert_error(cli("unit", "activate", MISSING_UUID), "not_found")


def test_round_trip_multiple_times(cli):
    u = mk(cli, capacity=9)
    for _ in range(2):
        d = ok(cli("unit", "deactivate", u["uuid"]))
        assert (d["status"], d["reserved_capacity"]) == ("inactive", 9)
        a = ok(cli("unit", "activate", u["uuid"]))
        assert (a["status"], a["reserved_capacity"]) == ("active", 0)


def test_list_filter_by_status_after_transition(cli):
    a = mk(cli, host="h1")
    b = mk(cli, host="h2")
    ok(cli("unit", "deactivate", b["uuid"]))
    inactive = ok(cli("unit", "list", "--filter", "status=inactive"))
    assert [u["uuid"] for u in inactive] == [b["uuid"]]
    active = ok(cli("unit", "list", "--filter", "status=active"))
    assert [u["uuid"] for u in active] == [a["uuid"]]


# ---------------------------------------------------------------- ledger

def test_ledger_empty_store(cli):
    assert ledger(cli) == set()


def test_ledger_units_without_capabilities(cli):
    mk(cli)
    mk(cli, capabilities=[])
    assert ledger(cli) == set()


def test_ledger_union_unique(cli):
    mk(cli, capabilities=["a", "b"])
    mk(cli, capabilities=["b", "c"], host="h2")
    assert ledger(cli) == {"a", "b", "c"}


def test_ledger_deactivate_removes_capabilities(cli):
    u = mk(cli, capabilities=["a", "b"])
    mk(cli, capabilities=["c"], host="h2")
    ok(cli("unit", "deactivate", u["uuid"]))
    assert ledger(cli) == {"c"}


def test_ledger_shared_capability_kept_while_any_active(cli):
    a = mk(cli, capabilities=["shared", "only-a"])
    b = mk(cli, capabilities=["shared", "only-b"], host="h2")
    ok(cli("unit", "deactivate", a["uuid"]))
    assert ledger(cli) == {"shared", "only-b"}
    ok(cli("unit", "deactivate", b["uuid"]))
    assert ledger(cli) == set()


def test_ledger_activate_restores_capabilities(cli):
    a = mk(cli, capabilities=["x", "y"])
    mk(cli, capabilities=["y", "z"], host="h2")
    ok(cli("unit", "deactivate", a["uuid"]))
    assert ledger(cli) == {"y", "z"}
    ok(cli("unit", "activate", a["uuid"]))
    assert ledger(cli) == {"x", "y", "z"}


def test_ledger_unchanged_by_failed_transitions(cli):
    a = mk(cli, capabilities=["p"])
    b = mk(cli, capabilities=["q"], host="h2")
    ok(cli("unit", "deactivate", b["uuid"]))
    assert_error(cli("unit", "activate", a["uuid"]), "invalid_transition")
    assert_error(cli("unit", "deactivate", b["uuid"]), "invalid_transition")
    assert_error(cli("unit", "activate", MISSING_UUID), "not_found")
    assert ledger(cli) == {"p"}


def test_ledger_unchanged_by_invalid_create(cli):
    mk(cli, capabilities=["p"])
    assert_error(cli("unit", "create", stdin=payload(capabilities=["q", 1])), "validation_error")
    assert ledger(cli) == {"p"}
