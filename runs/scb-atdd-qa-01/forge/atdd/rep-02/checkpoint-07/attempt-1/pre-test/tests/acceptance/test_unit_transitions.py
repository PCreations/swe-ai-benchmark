"""Acceptance tests for unit capabilities, activate/deactivate and the capability ledger."""
import json
import os
import subprocess
import sys

import pytest

from conftest import FORGE, ROOT, TIMEOUT, Result, assert_error

MISSING_UUID = "00000000-0000-4000-8000-000000000000"


def run(forge, *args, stdin=None):
    if stdin is not None and not isinstance(stdin, str):
        stdin = json.dumps(stdin)
    proc = subprocess.run(
        [sys.executable, str(FORGE), "--data-dir", forge.data_dir, *args],
        input=stdin if stdin is not None else "",
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        env=dict(os.environ),
    )
    return Result(proc)


def payload(**overrides):
    p = {"category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4}
    p.update(overrides)
    return p


def create_ok(forge, **overrides):
    r = run(forge, "unit", "create", stdin=payload(**overrides))
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r.json


def ok(result):
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    return result.json


def get(forge, uid):
    return ok(run(forge, "unit", "get", uid))


def list_units(forge, *args):
    return ok(run(forge, "unit", "list", *args))


def activate(forge, uid):
    return run(forge, "unit", "activate", uid)


def deactivate(forge, uid):
    return run(forge, "unit", "deactivate", uid)


def ledger(forge):
    body = ok(run(forge, "ledger", "capabilities"))
    assert isinstance(body, list), body
    assert len(body) == len(set(body)), body
    return sorted(body)


# ------------------------------------------------------------ create / fields

def test_create_without_capabilities_defaults(forge):
    u = create_ok(forge, capacity=7)
    assert u["capabilities"] == []
    assert u["reserved_capacity"] == 0
    assert u["status"] == "active"
    g = get(forge, u["uuid"])
    assert g["capabilities"] == []
    assert g["reserved_capacity"] == 0


def test_create_capabilities_sorted(forge):
    u = create_ok(forge, capabilities=["zeta", "alpha", "mid"])
    assert u["capabilities"] == ["alpha", "mid", "zeta"]
    assert get(forge, u["uuid"])["capabilities"] == ["alpha", "mid", "zeta"]
    listed = list_units(forge)
    assert listed[0]["capabilities"] == ["alpha", "mid", "zeta"]
    assert listed[0]["reserved_capacity"] == 0


def test_create_capabilities_sorting_is_lexicographic(forge):
    u = create_ok(forge, capabilities=["b", "B", "a10", "a2"])
    assert u["capabilities"] == ["B", "a10", "a2", "b"]


def test_create_empty_capabilities(forge):
    u = create_ok(forge, capabilities=[])
    assert u["capabilities"] == []


@pytest.mark.parametrize("value", [
    "fp16", 3, {"a": 1}, None, True, ["ok", 1], [None], [["x"]],
])
def test_create_invalid_capabilities(forge, value):
    r = run(forge, "unit", "create", stdin=payload(capabilities=value))
    body = assert_error(r, "validation_error")
    assert "capabilities" in json.dumps(body["detail"])
    assert list_units(forge) == []


# ------------------------------------------------------------ deactivate

def test_deactivate_active_unit(forge):
    u = create_ok(forge, capacity=9, capabilities=["x"])
    body = ok(deactivate(forge, u["uuid"]))
    assert body["uuid"] == u["uuid"]
    assert body["status"] == "inactive"
    assert body["reserved_capacity"] == 9
    assert body["capacity"] == 9
    assert body["capabilities"] == ["x"]
    for k in ("category", "manufacturer", "host", "parent_uuid", "created_at"):
        assert body[k] == u[k]


def test_deactivate_persists(forge):
    u = create_ok(forge, capacity=5)
    ok(deactivate(forge, u["uuid"]))
    g = get(forge, u["uuid"])
    assert g["status"] == "inactive"
    assert g["reserved_capacity"] == 5
    listed = list_units(forge)
    assert listed[0]["status"] == "inactive"
    assert listed[0]["reserved_capacity"] == 5


def test_deactivate_zero_capacity(forge):
    u = create_ok(forge, capacity=0)
    body = ok(deactivate(forge, u["uuid"]))
    assert body["status"] == "inactive"
    assert body["reserved_capacity"] == 0


def test_deactivate_inactive_is_invalid_transition(forge):
    u = create_ok(forge, capacity=3)
    ok(deactivate(forge, u["uuid"]))
    assert_error(deactivate(forge, u["uuid"]), "invalid_transition")
    g = get(forge, u["uuid"])
    assert g["status"] == "inactive"
    assert g["reserved_capacity"] == 3


def test_deactivate_not_found(forge):
    create_ok(forge)
    assert_error(deactivate(forge, MISSING_UUID), "not_found")


def test_deactivate_only_affects_target(forge):
    a = create_ok(forge, host="a", capacity=2)
    b = create_ok(forge, host="b", capacity=3)
    ok(deactivate(forge, a["uuid"]))
    gb = get(forge, b["uuid"])
    assert gb["status"] == "active"
    assert gb["reserved_capacity"] == 0


# ------------------------------------------------------------ activate

def test_activate_active_is_invalid_transition(forge):
    u = create_ok(forge, capacity=3)
    assert_error(activate(forge, u["uuid"]), "invalid_transition")
    g = get(forge, u["uuid"])
    assert g["status"] == "active"
    assert g["reserved_capacity"] == 0


def test_activate_inactive_unit(forge):
    u = create_ok(forge, capacity=6, capabilities=["b", "a"])
    ok(deactivate(forge, u["uuid"]))
    body = ok(activate(forge, u["uuid"]))
    assert body["uuid"] == u["uuid"]
    assert body["status"] == "active"
    assert body["reserved_capacity"] == 0
    assert body["capacity"] == 6
    assert body["capabilities"] == ["a", "b"]
    g = get(forge, u["uuid"])
    assert g["status"] == "active"
    assert g["reserved_capacity"] == 0


def test_activate_not_found(forge):
    assert_error(activate(forge, MISSING_UUID), "not_found")


def test_round_trip_multiple_times(forge):
    u = create_ok(forge, capacity=4)
    for _ in range(2):
        assert ok(deactivate(forge, u["uuid"]))["status"] == "inactive"
        assert ok(activate(forge, u["uuid"]))["status"] == "active"
    assert get(forge, u["uuid"])["reserved_capacity"] == 0


def test_status_filter_reflects_transitions(forge):
    a = create_ok(forge, host="a")
    b = create_ok(forge, host="b")
    ok(deactivate(forge, b["uuid"]))
    assert [u["uuid"] for u in list_units(forge, "--filter", "status=inactive")] == [b["uuid"]]
    assert [u["uuid"] for u in list_units(forge, "--filter", "status=active")] == [a["uuid"]]


# ------------------------------------------------------------ ledger

def test_ledger_empty(forge):
    assert ledger(forge) == []


def test_ledger_unit_without_capabilities(forge):
    create_ok(forge)
    assert ledger(forge) == []


def test_ledger_union_unique(forge):
    create_ok(forge, host="a", capabilities=["fp16", "nvlink"])
    create_ok(forge, host="b", capabilities=["fp16", "int8"])
    assert ledger(forge) == ["fp16", "int8", "nvlink"]


def test_ledger_removes_on_deactivate_and_restores_on_activate(forge):
    a = create_ok(forge, host="a", capabilities=["fp16", "nvlink"])
    b = create_ok(forge, host="b", capabilities=["fp16", "int8"])
    ok(deactivate(forge, a["uuid"]))
    # fp16 still contributed by b
    assert ledger(forge) == ["fp16", "int8"]
    ok(deactivate(forge, b["uuid"]))
    assert ledger(forge) == []
    ok(activate(forge, a["uuid"]))
    assert ledger(forge) == ["fp16", "nvlink"]
    ok(activate(forge, b["uuid"]))
    assert ledger(forge) == ["fp16", "int8", "nvlink"]


def test_ledger_unchanged_by_failed_transition(forge):
    create_ok(forge, capabilities=["x"])
    assert_error(activate(forge, MISSING_UUID), "not_found")
    assert_error(deactivate(forge, MISSING_UUID), "not_found")
    assert ledger(forge) == ["x"]
