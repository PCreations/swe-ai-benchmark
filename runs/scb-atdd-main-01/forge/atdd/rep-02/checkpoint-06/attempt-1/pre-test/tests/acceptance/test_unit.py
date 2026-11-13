import re

import pytest

from conftest import assert_error, detail_text

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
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
MISSING_UUID = "00000000-0000-4000-8000-000000000000"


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


def list_ok(forge, *args):
    r = unit(forge, "list", *args)
    assert r.returncode == 0, r
    assert isinstance(r.json, list), r
    return r.json


def order_key(u):
    return (u["host"], u["category"], u["created_at"], u["uuid"])


# ---------------------------------------------------------------- create

def test_create_returns_full_record(forge):
    u = create_ok(forge, category="gpu", manufacturer="nvidia", host="node-1", capacity=8)
    assert set(u.keys()) == UNIT_KEYS, u
    assert UUID_RE.match(u["uuid"]), u
    assert TS_RE.match(u["created_at"]), u
    assert u["category"] == "gpu"
    assert u["manufacturer"] == "nvidia"
    assert u["host"] == "node-1"
    assert u["capacity"] == 8
    assert u["status"] == "active"
    assert u["parent_uuid"] is None
    assert u["module_uuids"] == []
    assert u["capabilities"] == []
    assert u["reserved_capacity"] == 0


def test_create_capacity_zero_allowed(forge):
    u = create_ok(forge, capacity=0)
    assert u["capacity"] == 0


def test_create_with_parent(forge):
    parent = create_ok(forge, host="p")
    child = create_ok(forge, host="p", category="nic", parent_uuid=parent["uuid"])
    assert child["parent_uuid"] == parent["uuid"]
    assert child["status"] == "active"
    # no embedding of hierarchy
    got_parent = unit(forge, "get", parent["uuid"]).json
    assert set(got_parent.keys()) == UNIT_KEYS
    assert got_parent == parent
    got_child = unit(forge, "get", child["uuid"]).json
    assert got_child == child


def test_create_grandchild(forge):
    a = create_ok(forge)
    b = create_ok(forge, parent_uuid=a["uuid"])
    c = create_ok(forge, parent_uuid=b["uuid"])
    assert c["parent_uuid"] == b["uuid"]
    assert len(list_ok(forge)) == 3


def test_create_nonexistent_parent_not_found(forge):
    r = unit(forge, "create", stdin=payload(parent_uuid=MISSING_UUID))
    assert_error(r, "not_found")
    assert list_ok(forge) == []


@pytest.mark.parametrize("field", ["category", "manufacturer", "host", "capacity"])
def test_create_missing_required_field(forge, field):
    p = payload()
    del p[field]
    r = unit(forge, "create", stdin=p)
    assert_error(r, "validation_error")
    assert field in detail_text(r)
    assert list_ok(forge) == []


@pytest.mark.parametrize("field", ["category", "manufacturer", "host"])
@pytest.mark.parametrize("value", ["", 5, None, ["x"]])
def test_create_invalid_string_field(forge, field, value):
    p = payload()
    p[field] = value
    r = unit(forge, "create", stdin=p)
    assert_error(r, "validation_error")
    assert field in detail_text(r)
    assert list_ok(forge) == []


@pytest.mark.parametrize("value", [-1, True, False, 1.5, 2.0, "4", None, [1]])
def test_create_invalid_capacity(forge, value):
    r = unit(forge, "create", stdin=payload(capacity=value))
    assert_error(r, "validation_error")
    assert "capacity" in detail_text(r)
    assert list_ok(forge) == []


@pytest.mark.parametrize("value", ["", 7, True, ["x"], {"a": 1}])
def test_create_invalid_parent_uuid(forge, value):
    r = unit(forge, "create", stdin=payload(parent_uuid=value))
    assert_error(r, "validation_error")
    assert "parent_uuid" in detail_text(r)
    assert list_ok(forge) == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("uuid", MISSING_UUID),
        ("status", "active"),
        ("module_uuids", []),
        ("created_at", "2020-01-01T00:00:00Z"),
    ],
)
def test_create_system_field_rejected(forge, field, value):
    p = payload()
    p[field] = value
    r = unit(forge, "create", stdin=p)
    assert_error(r, "validation_error")
    assert field in detail_text(r)
    assert list_ok(forge) == []


def test_create_enumerates_all_failing_fields(forge):
    p = {"category": "", "host": 3, "capacity": -2, "parent_uuid": "", "status": "x"}
    r = unit(forge, "create", stdin=p)
    assert_error(r, "validation_error")
    text = detail_text(r)
    for field in ("category", "manufacturer", "host", "capacity", "parent_uuid", "status"):
        assert field in text, (field, text)


def test_create_non_object_payload(forge):
    r = unit(forge, "create", stdin=[payload()])
    assert_error(r, "validation_error")


def test_create_invalid_json(forge):
    r = unit(forge, "create", stdin="{not json")
    assert_error(r, "validation_error")


def test_create_assigns_unique_uuids(forge):
    uuids = {create_ok(forge)["uuid"] for _ in range(3)}
    assert len(uuids) == 3


# ---------------------------------------------------------------- get

def test_get_returns_unit(forge):
    u = create_ok(forge, manufacturer="m1")
    r = unit(forge, "get", u["uuid"])
    assert r.returncode == 0, r
    assert r.json == u


def test_get_nonexistent_not_found(forge):
    create_ok(forge)
    r = unit(forge, "get", MISSING_UUID)
    assert_error(r, "not_found")


# ---------------------------------------------------------------- list

def test_list_empty(forge):
    assert list_ok(forge) == []


def test_list_ordering(forge):
    specs = [
        ("h2", "gpu"),
        ("h1", "nic"),
        ("h1", "gpu"),
        ("h3", "aaa"),
        ("h1", "gpu"),
        ("h2", "cpu"),
    ]
    created = [create_ok(forge, host=h, category=c) for h, c in specs]
    out = list_ok(forge)
    assert len(out) == len(created)
    assert out == sorted(created, key=order_key)
    assert [(u["host"], u["category"]) for u in out] == [
        ("h1", "gpu"),
        ("h1", "gpu"),
        ("h1", "nic"),
        ("h2", "cpu"),
        ("h2", "gpu"),
        ("h3", "aaa"),
    ]


def test_list_ordering_is_lexicographic(forge):
    a = create_ok(forge, host="b", category="x")
    b = create_ok(forge, host="B", category="x")
    c = create_ok(forge, host="a10", category="x")
    d = create_ok(forge, host="a9", category="x")
    out = list_ok(forge)
    assert [u["uuid"] for u in out] == [b["uuid"], c["uuid"], d["uuid"], a["uuid"]]


def test_list_includes_children(forge):
    p = create_ok(forge, host="z")
    c = create_ok(forge, host="a", parent_uuid=p["uuid"])
    out = list_ok(forge)
    assert [u["uuid"] for u in out] == [c["uuid"], p["uuid"]]
    for u in out:
        assert set(u.keys()) == UNIT_KEYS


@pytest.fixture
def populated(forge):
    units = {
        "a": create_ok(forge, category="gpu", manufacturer="nvidia", host="h1", capacity=8),
        "b": create_ok(forge, category="gpu", manufacturer="amd", host="h2", capacity=4),
        "c": create_ok(forge, category="cpu", manufacturer="amd", host="h1", capacity=4),
        "d": create_ok(forge, category="GPU", manufacturer="nvidia", host="h1", capacity=0),
    }
    units["e"] = create_ok(
        forge, category="nic", manufacturer="nvidia", host="h1", capacity=8,
        parent_uuid=units["a"]["uuid"],
    )
    return forge, units


def ids(out):
    return sorted(u["uuid"] for u in out)


def expect(units, *keys):
    return sorted(units[k]["uuid"] for k in keys)


def test_list_filter_category(populated):
    forge, u = populated
    out = list_ok(forge, "--category", "gpu")
    assert ids(out) == expect(u, "a", "b")
    assert out == sorted(out, key=order_key)


def test_list_filter_manufacturer(populated):
    forge, u = populated
    assert ids(list_ok(forge, "--manufacturer", "amd")) == expect(u, "b", "c")


def test_list_filter_host(populated):
    forge, u = populated
    assert ids(list_ok(forge, "--host", "h1")) == expect(u, "a", "c", "d", "e")


def test_list_named_filters_conjunctive(populated):
    forge, u = populated
    out = list_ok(forge, "--host", "h1", "--manufacturer", "nvidia", "--category", "gpu")
    assert ids(out) == expect(u, "a")


def test_list_named_filter_no_match(populated):
    forge, _ = populated
    assert list_ok(forge, "--host", "H1") == []


def test_generic_filter_string(populated):
    forge, u = populated
    assert ids(list_ok(forge, "--filter", "manufacturer=nvidia")) == expect(u, "a", "d", "e")


def test_generic_filter_case_sensitive(populated):
    forge, u = populated
    assert ids(list_ok(forge, "--filter", "category=GPU")) == expect(u, "d")


def test_generic_filter_integer(populated):
    forge, u = populated
    assert ids(list_ok(forge, "--filter", "capacity=8")) == expect(u, "a", "e")
    assert ids(list_ok(forge, "--filter", "capacity=0")) == expect(u, "d")
    assert list_ok(forge, "--filter", "capacity=08") == []


def test_generic_filter_null(populated):
    forge, u = populated
    assert ids(list_ok(forge, "--filter", "parent_uuid=null")) == expect(u, "a", "b", "c", "d")


def test_generic_filter_parent_uuid(populated):
    forge, u = populated
    assert ids(list_ok(forge, "--filter", f"parent_uuid={u['a']['uuid']}")) == expect(u, "e")


def test_generic_filter_uuid_and_status(populated):
    forge, u = populated
    assert ids(list_ok(forge, "--filter", f"uuid={u['c']['uuid']}")) == expect(u, "c")
    assert ids(list_ok(forge, "--filter", "status=active")) == expect(u, "a", "b", "c", "d", "e")


def test_generic_filter_multiple_conjunctive(populated):
    forge, u = populated
    out = list_ok(forge, "--filter", "host=h1", "--filter", "capacity=8")
    assert ids(out) == expect(u, "a", "e")
    out = list_ok(forge, "--filter", "host=h1", "--filter", "capacity=8",
                  "--filter", "parent_uuid=null")
    assert ids(out) == expect(u, "a")


def test_generic_and_named_compose(populated):
    forge, u = populated
    out = list_ok(forge, "--manufacturer", "amd", "--filter", "capacity=4", "--host", "h2")
    assert ids(out) == expect(u, "b")
    assert list_ok(forge, "--category", "cpu", "--filter", "category=gpu") == []


def test_generic_filter_nonexistent_field(populated):
    forge, _ = populated
    assert list_ok(forge, "--filter", "color=red") == []
    assert list_ok(forge, "--filter", "color=null") == []


def test_generic_filter_missing_equals(populated):
    forge, _ = populated
    r = unit(forge, "list", "--filter", "host")
    assert_error(r, "validation_error")


def test_generic_filter_splits_on_first_equals(forge):
    a = create_ok(forge, host="k=v")
    create_ok(forge, host="k")
    out = list_ok(forge, "--filter", "host=k=v")
    assert [x["uuid"] for x in out] == [a["uuid"]]


def test_generic_filter_empty_value(populated):
    forge, _ = populated
    assert list_ok(forge, "--filter", "host=") == []


def test_list_persists_across_invocations(forge):
    a = create_ok(forge, host="x")
    out = list_ok(forge)
    assert out == [a]
    assert unit(forge, "get", a["uuid"]).json == a


def test_units_do_not_affect_blueprints(forge):
    create_ok(forge)
    r = forge.blueprint("list")
    assert r.returncode == 0, r
    assert r.json == []
