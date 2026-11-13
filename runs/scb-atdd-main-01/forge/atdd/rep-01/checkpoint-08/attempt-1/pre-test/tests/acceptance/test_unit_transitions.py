import json
import subprocess
import sys

import pytest

from conftest import FORGE, legacy_view

MISSING = "00000000-0000-4000-8000-000000000000"
UNIT_KEYS = {
    "uuid",
    "category",
    "manufacturer",
    "host",
    "status",
    "parent_uuid",
    "module_uuids",
    "capacity",
    "created_at",
    "capabilities",
    "reserved_capacity",
}


class R:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.raw = json.loads(proc.stdout)
            self.json = legacy_view(self.raw)
        except (ValueError, TypeError):
            self.raw = None
            self.json = None

    def __repr__(self):
        return f"R(code={self.code}, stdout={self.stdout!r}, stderr={self.stderr!r})"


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
        return R(proc)

    return run


def assert_error(r, category):
    assert r.code == 1, r
    assert isinstance(r.json, dict), r
    assert r.json.get("error") == category, r


def make_unit(cli, **over):
    p = {"category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 8}
    p.update(over)
    r = cli("unit", "create", stdin=p)
    assert r.code == 0, r
    return r.json


def ledger(cli):
    r = cli("ledger", "capabilities")
    assert r.code == 0, r
    assert isinstance(r.json, list), r
    assert all(isinstance(c, str) for c in r.json), r
    assert len(r.json) == len(set(r.json)), r
    return set(r.json)


def activate(cli, uid):
    return cli("unit", "activate", uid)


def deactivate(cli, uid):
    return cli("unit", "deactivate", uid)


# ---------- new fields on create ----------

def test_create_without_capabilities_defaults(cli):
    u = make_unit(cli)
    assert set(u.keys()) == UNIT_KEYS
    assert u["capabilities"] == []
    assert u["reserved_capacity"] == 0
    assert u["status"] == "active"


def test_create_with_capabilities_sorted(cli):
    u = make_unit(cli, capabilities=["zeta", "alpha", "Mid", "beta"])
    assert u["capabilities"] == ["Mid", "alpha", "beta", "zeta"]
    assert u["reserved_capacity"] == 0


def test_create_with_empty_capabilities(cli):
    u = make_unit(cli, capabilities=[])
    assert u["capabilities"] == []


def test_get_and_list_include_new_fields(cli):
    u = make_unit(cli, capabilities=["b", "a"], capacity=5)
    g = cli("unit", "get", u["uuid"])
    assert g.code == 0, g
    assert g.json == u
    assert g.json["capabilities"] == ["a", "b"]
    assert g.json["reserved_capacity"] == 0
    lst = cli("unit", "list")
    assert lst.code == 0, lst
    assert len(lst.json) == 1
    assert set(lst.json[0].keys()) == UNIT_KEYS
    assert lst.json[0]["capabilities"] == ["a", "b"]
    assert lst.json[0]["reserved_capacity"] == 0


@pytest.mark.parametrize(
    "caps",
    ["fast", 5, {"a": 1}, True, [1], ["ok", 2], [None], [["nested"]], [{"a": "b"}]],
)
def test_create_invalid_capabilities(cli, caps):
    p = {"category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 8,
         "capabilities": caps}
    r = cli("unit", "create", stdin=p)
    assert_error(r, "validation_error")
    lst = cli("unit", "list")
    assert lst.code == 0, lst
    assert lst.json == []


# ---------- deactivate ----------

def test_deactivate_returns_updated_unit(cli):
    u = make_unit(cli, capacity=12, capabilities=["x", "a"])
    r = deactivate(cli, u["uuid"])
    assert r.code == 0, r
    assert set(r.json.keys()) == UNIT_KEYS
    assert r.json["uuid"] == u["uuid"]
    assert r.json["status"] == "inactive"
    assert r.json["reserved_capacity"] == 12
    assert r.json["capacity"] == 12
    assert r.json["capabilities"] == ["a", "x"]
    for k in ("category", "manufacturer", "host", "parent_uuid", "module_uuids", "created_at"):
        assert r.json[k] == u[k]


def test_deactivate_persists(cli):
    u = make_unit(cli, capacity=7)
    d = deactivate(cli, u["uuid"])
    assert d.code == 0, d
    g = cli("unit", "get", u["uuid"])
    assert g.code == 0, g
    assert g.json == d.json
    assert g.json["status"] == "inactive"
    assert g.json["reserved_capacity"] == 7
    lst = cli("unit", "list")
    assert lst.json == [d.json]


def test_deactivate_capacity_zero(cli):
    u = make_unit(cli, capacity=0)
    r = deactivate(cli, u["uuid"])
    assert r.code == 0, r
    assert r.json["reserved_capacity"] == 0
    assert r.json["status"] == "inactive"


def test_deactivate_inactive_is_invalid_transition(cli):
    u = make_unit(cli, capacity=4)
    assert deactivate(cli, u["uuid"]).code == 0
    r = deactivate(cli, u["uuid"])
    assert_error(r, "invalid_transition")
    g = cli("unit", "get", u["uuid"])
    assert g.json["status"] == "inactive"
    assert g.json["reserved_capacity"] == 4


def test_deactivate_not_found(cli):
    make_unit(cli)
    assert_error(deactivate(cli, MISSING), "not_found")


# ---------- activate ----------

def test_activate_active_is_invalid_transition(cli):
    u = make_unit(cli, capacity=4)
    r = activate(cli, u["uuid"])
    assert_error(r, "invalid_transition")
    g = cli("unit", "get", u["uuid"])
    assert g.json == u


def test_activate_after_deactivate(cli):
    u = make_unit(cli, capacity=9, capabilities=["c"])
    assert deactivate(cli, u["uuid"]).code == 0
    r = activate(cli, u["uuid"])
    assert r.code == 0, r
    assert set(r.json.keys()) == UNIT_KEYS
    assert r.json["status"] == "active"
    assert r.json["reserved_capacity"] == 0
    assert r.json["capacity"] == 9
    assert r.json["capabilities"] == ["c"]
    g = cli("unit", "get", u["uuid"])
    assert g.json == r.json
    assert g.json == u


def test_activate_not_found(cli):
    assert_error(activate(cli, MISSING), "not_found")


def test_full_cycle_twice(cli):
    u = make_unit(cli, capacity=3)
    for _ in range(2):
        d = deactivate(cli, u["uuid"])
        assert d.code == 0, d
        assert d.json["status"] == "inactive"
        assert d.json["reserved_capacity"] == 3
        a = activate(cli, u["uuid"])
        assert a.code == 0, a
        assert a.json["status"] == "active"
        assert a.json["reserved_capacity"] == 0


def test_transition_only_affects_target(cli):
    u1 = make_unit(cli, host="h1", capacity=2)
    u2 = make_unit(cli, host="h2", capacity=5)
    assert deactivate(cli, u1["uuid"]).code == 0
    g2 = cli("unit", "get", u2["uuid"])
    assert g2.json == u2


def test_list_filter_by_status(cli):
    u1 = make_unit(cli, host="h1")
    u2 = make_unit(cli, host="h2")
    d = deactivate(cli, u1["uuid"])
    r = cli("unit", "list", "--filter", "status=inactive")
    assert r.code == 0, r
    assert r.json == [d.json]
    r = cli("unit", "list", "--filter", "status=active")
    assert r.json == [u2]


# ---------- ledger ----------

def test_ledger_empty(cli):
    assert ledger(cli) == set()


def test_ledger_units_without_capabilities(cli):
    make_unit(cli)
    assert ledger(cli) == set()


def test_ledger_union_of_active_units(cli):
    make_unit(cli, capabilities=["a", "b"])
    make_unit(cli, capabilities=["b", "c"])
    make_unit(cli)
    assert ledger(cli) == {"a", "b", "c"}


def test_ledger_deactivate_removes_capabilities(cli):
    u = make_unit(cli, capabilities=["a", "b"])
    assert ledger(cli) == {"a", "b"}
    assert deactivate(cli, u["uuid"]).code == 0
    assert ledger(cli) == set()


def test_ledger_shared_capability_kept_while_other_active(cli):
    u1 = make_unit(cli, capabilities=["shared", "only1"])
    u2 = make_unit(cli, capabilities=["shared", "only2"])
    assert deactivate(cli, u1["uuid"]).code == 0
    assert ledger(cli) == {"shared", "only2"}
    assert deactivate(cli, u2["uuid"]).code == 0
    assert ledger(cli) == set()
    assert activate(cli, u1["uuid"]).code == 0
    assert ledger(cli) == {"shared", "only1"}


def test_ledger_activate_restores_capabilities(cli):
    u = make_unit(cli, capabilities=["gpu.fp16", "nvlink"])
    assert deactivate(cli, u["uuid"]).code == 0
    assert ledger(cli) == set()
    assert activate(cli, u["uuid"]).code == 0
    assert ledger(cli) == {"gpu.fp16", "nvlink"}


def test_ledger_unchanged_by_failed_transition(cli):
    u = make_unit(cli, capabilities=["a"])
    assert_error(activate(cli, u["uuid"]), "invalid_transition")
    assert ledger(cli) == {"a"}
    assert deactivate(cli, u["uuid"]).code == 0
    assert_error(deactivate(cli, u["uuid"]), "invalid_transition")
    assert ledger(cli) == set()
