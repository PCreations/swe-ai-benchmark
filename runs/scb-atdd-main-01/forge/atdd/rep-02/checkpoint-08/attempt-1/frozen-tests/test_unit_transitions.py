import pytest

from conftest import assert_error, detail_text

MISSING_UUID = "00000000-0000-4000-8000-000000000000"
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


def unit(forge, *args, stdin=""):
    return forge.run("unit", *args, stdin=stdin)


def payload(category="gpu", manufacturer="acme", host="h1", capacity=4, **extra):
    p = {"category": category, "manufacturer": manufacturer, "host": host, "capacity": capacity}
    p.update(extra)
    return p


def create_ok(forge, **kw):
    r = unit(forge, "create", stdin=payload(**kw))
    assert r.returncode == 0, r
    assert isinstance(r.json, dict), r
    return r.json


def get_ok(forge, uuid):
    r = unit(forge, "get", uuid)
    assert r.returncode == 0, r
    return r.json


def list_ok(forge, *args):
    r = unit(forge, "list", *args)
    assert r.returncode == 0, r
    assert isinstance(r.json, list), r
    return r.json


def activate(forge, uuid):
    return unit(forge, "activate", uuid)


def deactivate(forge, uuid):
    return unit(forge, "deactivate", uuid)


def deactivate_ok(forge, uuid):
    r = deactivate(forge, uuid)
    assert r.returncode == 0, r
    assert isinstance(r.json, dict), r
    return r.json


def activate_ok(forge, uuid):
    r = activate(forge, uuid)
    assert r.returncode == 0, r
    assert isinstance(r.json, dict), r
    return r.json


def ledger(forge):
    r = forge.run("ledger", "capabilities")
    assert r.returncode == 0, r
    assert isinstance(r.json, list), r
    assert all(isinstance(c, str) for c in r.json), r
    assert len(r.json) == len(set(r.json)), r
    return r.json


# ---------------------------------------------------------------- create

def test_create_without_capabilities_defaults_empty(forge):
    u = create_ok(forge)
    assert set(u.keys()) == UNIT_KEYS, u
    assert u["capabilities"] == []
    assert u["reserved_capacity"] == 0
    assert get_ok(forge, u["uuid"]) == u


def test_create_with_capabilities_sorted(forge):
    u = create_ok(forge, capabilities=["fp16", "cuda", "Bf16", "avx"])
    assert u["capabilities"] == ["Bf16", "avx", "cuda", "fp16"]
    assert u["reserved_capacity"] == 0
    assert u["status"] == "active"
    got = get_ok(forge, u["uuid"])
    assert got == u


def test_create_with_empty_capabilities(forge):
    u = create_ok(forge, capabilities=[])
    assert u["capabilities"] == []


def test_capabilities_in_list_output(forge):
    a = create_ok(forge, host="h1", capabilities=["z", "a"])
    b = create_ok(forge, host="h2")
    out = list_ok(forge)
    assert out == [a, b]
    for u in out:
        assert set(u.keys()) == UNIT_KEYS
    assert out[0]["capabilities"] == ["a", "z"]
    assert out[0]["reserved_capacity"] == 0
    assert out[1]["capabilities"] == []


@pytest.mark.parametrize(
    "value",
    ["cuda", 5, True, {"a": "b"}, [1], ["ok", 2], [None], [["x"]], None],
)
def test_create_invalid_capabilities(forge, value):
    r = unit(forge, "create", stdin=payload(capabilities=value))
    assert_error(r, "validation_error")
    assert "capabilities" in detail_text(r)
    assert list_ok(forge) == []


# ---------------------------------------------------------------- deactivate

def test_deactivate_active_unit(forge):
    u = create_ok(forge, capacity=8, capabilities=["cuda"])
    d = deactivate_ok(forge, u["uuid"])
    assert set(d.keys()) == UNIT_KEYS, d
    assert d["status"] == "inactive"
    assert d["reserved_capacity"] == 8
    assert d["capacity"] == 8
    assert d["capabilities"] == ["cuda"]
    for k in ("uuid", "category", "manufacturer", "host", "parent_uuid",
              "module_uuids", "created_at"):
        assert d[k] == u[k], k
    assert get_ok(forge, u["uuid"]) == d


def test_deactivate_zero_capacity(forge):
    u = create_ok(forge, capacity=0)
    d = deactivate_ok(forge, u["uuid"])
    assert d["status"] == "inactive"
    assert d["reserved_capacity"] == 0


def test_deactivate_inactive_is_invalid_transition(forge):
    u = create_ok(forge)
    d = deactivate_ok(forge, u["uuid"])
    r = deactivate(forge, u["uuid"])
    assert_error(r, "invalid_transition")
    assert get_ok(forge, u["uuid"]) == d


def test_deactivate_not_found(forge):
    create_ok(forge)
    assert_error(deactivate(forge, MISSING_UUID), "not_found")


def test_deactivate_reflected_in_list_and_filters(forge):
    a = create_ok(forge, host="h1", capacity=3)
    b = create_ok(forge, host="h2", capacity=5)
    deactivate_ok(forge, b["uuid"])
    out = list_ok(forge)
    assert [u["uuid"] for u in out] == [a["uuid"], b["uuid"]]
    assert out[0]["status"] == "active" and out[0]["reserved_capacity"] == 0
    assert out[1]["status"] == "inactive" and out[1]["reserved_capacity"] == 5
    assert [u["uuid"] for u in list_ok(forge, "--filter", "status=inactive")] == [b["uuid"]]
    assert [u["uuid"] for u in list_ok(forge, "--filter", "status=active")] == [a["uuid"]]


def test_deactivate_affects_only_target(forge):
    a = create_ok(forge, capabilities=["x"])
    b = create_ok(forge, capabilities=["y"])
    deactivate_ok(forge, a["uuid"])
    assert get_ok(forge, b["uuid"]) == b


# ---------------------------------------------------------------- activate

def test_activate_inactive_unit(forge):
    u = create_ok(forge, capacity=6, capabilities=["b", "a"])
    deactivate_ok(forge, u["uuid"])
    a = activate_ok(forge, u["uuid"])
    assert set(a.keys()) == UNIT_KEYS, a
    assert a["status"] == "active"
    assert a["reserved_capacity"] == 0
    assert a["capacity"] == 6
    assert a["capabilities"] == ["a", "b"]
    assert a == u
    assert get_ok(forge, u["uuid"]) == a


def test_activate_active_is_invalid_transition(forge):
    u = create_ok(forge)
    r = activate(forge, u["uuid"])
    assert_error(r, "invalid_transition")
    assert get_ok(forge, u["uuid"]) == u


def test_activate_not_found(forge):
    create_ok(forge)
    assert_error(activate(forge, MISSING_UUID), "not_found")


def test_repeated_round_trips(forge):
    u = create_ok(forge, capacity=2, capabilities=["c"])
    for _ in range(2):
        d = deactivate_ok(forge, u["uuid"])
        assert d["status"] == "inactive" and d["reserved_capacity"] == 2
        a = activate_ok(forge, u["uuid"])
        assert a == u


# ---------------------------------------------------------------- ledger

def test_ledger_empty(forge):
    assert ledger(forge) == []


def test_ledger_no_capabilities(forge):
    create_ok(forge)
    assert ledger(forge) == []


def test_ledger_union_of_active_units(forge):
    create_ok(forge, capabilities=["cuda", "fp16"])
    create_ok(forge, capabilities=["fp16", "avx"])
    create_ok(forge)
    assert sorted(ledger(forge)) == ["avx", "cuda", "fp16"]


def test_ledger_deactivate_removes_capabilities(forge):
    a = create_ok(forge, capabilities=["cuda", "fp16"])
    create_ok(forge, capabilities=["avx"])
    deactivate_ok(forge, a["uuid"])
    assert sorted(ledger(forge)) == ["avx"]


def test_ledger_shared_capability_kept_while_other_active(forge):
    a = create_ok(forge, capabilities=["cuda", "fp16"])
    b = create_ok(forge, capabilities=["cuda"])
    deactivate_ok(forge, a["uuid"])
    assert sorted(ledger(forge)) == ["cuda"]
    deactivate_ok(forge, b["uuid"])
    assert ledger(forge) == []


def test_ledger_activate_restores_capabilities(forge):
    a = create_ok(forge, capabilities=["cuda", "fp16"])
    b = create_ok(forge, capabilities=["cuda"])
    deactivate_ok(forge, a["uuid"])
    deactivate_ok(forge, b["uuid"])
    assert ledger(forge) == []
    activate_ok(forge, a["uuid"])
    assert sorted(ledger(forge)) == ["cuda", "fp16"]
    activate_ok(forge, b["uuid"])
    assert sorted(ledger(forge)) == ["cuda", "fp16"]
    deactivate_ok(forge, a["uuid"])
    assert sorted(ledger(forge)) == ["cuda"]


def test_ledger_unchanged_by_failed_transition(forge):
    a = create_ok(forge, capabilities=["cuda"])
    assert_error(activate(forge, a["uuid"]), "invalid_transition")
    assert ledger(forge) == ["cuda"]
    deactivate_ok(forge, a["uuid"])
    assert_error(deactivate(forge, a["uuid"]), "invalid_transition")
    assert ledger(forge) == []
