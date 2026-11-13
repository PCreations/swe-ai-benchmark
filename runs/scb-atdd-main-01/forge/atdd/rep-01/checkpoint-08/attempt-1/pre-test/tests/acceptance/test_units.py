import json
import re
import subprocess
import sys

import pytest

from conftest import FORGE, legacy_view

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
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


def detail_text(r):
    return json.dumps(r.json.get("detail"))


def payload(**over):
    p = {"category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 8}
    p.update(over)
    return {k: v for k, v in p.items() if v is not ...}


def make_unit(cli, **over):
    r = cli("unit", "create", stdin=payload(**over))
    assert r.code == 0, r
    return r.json


def sort_key(u):
    return (u["host"], u["category"], u["created_at"], u["uuid"])


# ---------- create ----------

def test_create_returns_full_record(cli):
    u = make_unit(cli, category="gpu", manufacturer="acme", host="node-1", capacity=16)
    assert set(u.keys()) == UNIT_KEYS
    assert UUID_RE.match(u["uuid"])
    assert TS_RE.match(u["created_at"])
    assert u["category"] == "gpu"
    assert u["manufacturer"] == "acme"
    assert u["host"] == "node-1"
    assert u["capacity"] == 16
    assert u["status"] == "active"
    assert u["parent_uuid"] is None
    assert u["module_uuids"] == []


def test_create_capacity_zero_allowed(cli):
    u = make_unit(cli, capacity=0)
    assert u["capacity"] == 0


def test_create_with_parent(cli):
    parent = make_unit(cli, category="chassis")
    child = make_unit(cli, category="gpu", parent_uuid=parent["uuid"])
    assert child["parent_uuid"] == parent["uuid"]
    assert child["uuid"] != parent["uuid"]
    # parent does not embed children
    g = cli("unit", "get", parent["uuid"])
    assert g.code == 0, g
    assert g.json == parent


def test_create_uuids_unique(cli):
    ids = {make_unit(cli)["uuid"] for _ in range(3)}
    assert len(ids) == 3


@pytest.mark.parametrize("field", ["category", "manufacturer", "host", "capacity"])
def test_create_missing_required_field(cli, field):
    r = cli("unit", "create", stdin=payload(**{field: ...}))
    assert_error(r, "validation_error")
    assert field in detail_text(r)


@pytest.mark.parametrize("field", ["category", "manufacturer", "host"])
@pytest.mark.parametrize("value", ["", 5, None, ["x"]])
def test_create_invalid_string_field(cli, field, value):
    r = cli("unit", "create", stdin=payload(**{field: value}))
    assert_error(r, "validation_error")
    assert field in detail_text(r)


@pytest.mark.parametrize("value", [-1, 1.5, "8", True, False, None, [1]])
def test_create_invalid_capacity(cli, value):
    r = cli("unit", "create", stdin=payload(capacity=value))
    assert_error(r, "validation_error")
    assert "capacity" in detail_text(r)


@pytest.mark.parametrize("value", ["", 5, True, ["x"], {"a": 1}])
def test_create_invalid_parent_uuid(cli, value):
    r = cli("unit", "create", stdin=payload(parent_uuid=value))
    assert_error(r, "validation_error")
    assert "parent_uuid" in detail_text(r)


def test_create_nonexistent_parent_is_not_found(cli):
    r = cli("unit", "create", stdin=payload(parent_uuid=MISSING))
    assert_error(r, "not_found")
    lst = cli("unit", "list")
    assert lst.code == 0, lst
    assert lst.json == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("uuid", MISSING),
        ("status", "active"),
        ("module_uuids", []),
        ("created_at", "2020-01-01T00:00:00Z"),
    ],
)
def test_create_system_fields_rejected(cli, field, value):
    r = cli("unit", "create", stdin=payload(**{field: value}))
    assert_error(r, "validation_error")
    assert field in detail_text(r)
    lst = cli("unit", "list")
    assert lst.json == []


def test_create_enumerates_all_failing_fields(cli):
    r = cli("unit", "create", stdin={"category": "", "capacity": True, "parent_uuid": "", "status": "x"})
    assert_error(r, "validation_error")
    text = detail_text(r)
    for f in ("category", "manufacturer", "host", "capacity", "parent_uuid", "status"):
        assert f in text, (f, r)


def test_create_empty_object_lists_all_required(cli):
    r = cli("unit", "create", stdin={})
    assert_error(r, "validation_error")
    text = detail_text(r)
    for f in ("category", "manufacturer", "host", "capacity"):
        assert f in text


def test_create_non_object_payload(cli):
    make_unit(cli)
    r = cli("unit", "create", stdin=[1, 2])
    assert_error(r, "validation_error")


def test_create_invalid_json(cli):
    make_unit(cli)
    r = cli("unit", "create", stdin="{not json")
    assert_error(r, "validation_error")


# ---------- get ----------

def test_get_returns_created_unit(cli):
    u = make_unit(cli)
    r = cli("unit", "get", u["uuid"])
    assert r.code == 0, r
    assert r.json == u


def test_get_nonexistent(cli):
    make_unit(cli)
    r = cli("unit", "get", MISSING)
    assert_error(r, "not_found")


# ---------- list ----------

def test_list_empty(cli):
    r = cli("unit", "list")
    assert r.code == 0, r
    assert r.json == []


def test_list_returns_all_including_children(cli):
    p = make_unit(cli, host="h1", category="chassis")
    c = make_unit(cli, host="h1", category="gpu", parent_uuid=p["uuid"])
    r = cli("unit", "list")
    assert r.code == 0, r
    assert {u["uuid"] for u in r.json} == {p["uuid"], c["uuid"]}
    by_id = {u["uuid"]: u for u in r.json}
    assert by_id[p["uuid"]] == p
    assert by_id[c["uuid"]] == c


def test_list_ordering_host_then_category(cli):
    specs = [
        ("hb", "gpu"),
        ("ha", "nic"),
        ("hb", "cpu"),
        ("ha", "cpu"),
        ("hc", "aaa"),
        ("ha", "gpu"),
    ]
    for host, cat in specs:
        make_unit(cli, host=host, category=cat)
    r = cli("unit", "list")
    assert r.code == 0, r
    got = [(u["host"], u["category"]) for u in r.json]
    assert got == sorted(specs)


def test_list_ordering_tiebreak_created_at_then_uuid(cli):
    for _ in range(4):
        make_unit(cli, host="same", category="same")
    make_unit(cli, host="other", category="x")
    r = cli("unit", "list")
    assert r.code == 0, r
    assert r.json == sorted(r.json, key=sort_key)
    assert len(r.json) == 5


def test_list_ordering_is_lexicographic_case_sensitive(cli):
    make_unit(cli, host="b")
    make_unit(cli, host="B")
    make_unit(cli, host="a")
    r = cli("unit", "list")
    assert [u["host"] for u in r.json] == ["B", "a", "b"]


def seed(cli):
    a = make_unit(cli, category="gpu", manufacturer="acme", host="h1", capacity=8)
    b = make_unit(cli, category="gpu", manufacturer="zeta", host="h2", capacity=16)
    c = make_unit(cli, category="cpu", manufacturer="acme", host="h2", capacity=8,
                  parent_uuid=b["uuid"])
    d = make_unit(cli, category="nic", manufacturer="Acme", host="h1", capacity=0,
                  parent_uuid=a["uuid"])
    return a, b, c, d


def ids(r):
    assert r.code == 0, r
    assert isinstance(r.json, list), r
    assert r.json == sorted(r.json, key=sort_key)
    return {u["uuid"] for u in r.json}


def test_list_filter_category(cli):
    a, b, c, d = seed(cli)
    assert ids(cli("unit", "list", "--category", "gpu")) == {a["uuid"], b["uuid"]}


def test_list_filter_manufacturer_case_sensitive(cli):
    a, b, c, d = seed(cli)
    assert ids(cli("unit", "list", "--manufacturer", "acme")) == {a["uuid"], c["uuid"]}
    assert ids(cli("unit", "list", "--manufacturer", "Acme")) == {d["uuid"]}
    assert ids(cli("unit", "list", "--manufacturer", "ACME")) == set()


def test_list_filter_host(cli):
    a, b, c, d = seed(cli)
    assert ids(cli("unit", "list", "--host", "h2")) == {b["uuid"], c["uuid"]}


def test_list_named_filters_conjunctive(cli):
    a, b, c, d = seed(cli)
    r = cli("unit", "list", "--host", "h2", "--category", "gpu")
    assert ids(r) == {b["uuid"]}
    r = cli("unit", "list", "--host", "h1", "--category", "gpu", "--manufacturer", "zeta")
    assert r.code == 0, r
    assert r.json == []


def test_list_no_match_returns_empty_array(cli):
    seed(cli)
    r = cli("unit", "list", "--category", "nope")
    assert r.code == 0, r
    assert r.json == []


def test_generic_filter_string_field(cli):
    a, b, c, d = seed(cli)
    assert ids(cli("unit", "list", "--filter", "manufacturer=zeta")) == {b["uuid"]}
    assert ids(cli("unit", "list", "--filter", "status=active")) == {
        a["uuid"], b["uuid"], c["uuid"], d["uuid"]
    }
    assert ids(cli("unit", "list", "--filter", f"uuid={c['uuid']}")) == {c["uuid"]}


def test_generic_filter_integer_field(cli):
    a, b, c, d = seed(cli)
    assert ids(cli("unit", "list", "--filter", "capacity=8")) == {a["uuid"], c["uuid"]}
    assert ids(cli("unit", "list", "--filter", "capacity=0")) == {d["uuid"]}
    assert ids(cli("unit", "list", "--filter", "capacity=08")) == set()
    assert ids(cli("unit", "list", "--filter", "capacity=8.0")) == set()


def test_generic_filter_null_field(cli):
    a, b, c, d = seed(cli)
    assert ids(cli("unit", "list", "--filter", "parent_uuid=null")) == {a["uuid"], b["uuid"]}


def test_generic_filter_parent_uuid_value(cli):
    a, b, c, d = seed(cli)
    assert ids(cli("unit", "list", "--filter", f"parent_uuid={a['uuid']}")) == {d["uuid"]}


def test_generic_filter_nonexistent_field_matches_none(cli):
    seed(cli)
    r = cli("unit", "list", "--filter", "colour=red")
    assert r.code == 0, r
    assert r.json == []


def test_generic_filter_splits_on_first_equals(cli):
    u = make_unit(cli, host="a=b")
    make_unit(cli, host="a")
    assert ids(cli("unit", "list", "--filter", "host=a=b")) == {u["uuid"]}


def test_generic_filter_case_sensitive(cli):
    seed(cli)
    r = cli("unit", "list", "--filter", "category=GPU")
    assert r.code == 0, r
    assert r.json == []


def test_generic_filter_multiple_conjunctive(cli):
    a, b, c, d = seed(cli)
    r = cli("unit", "list", "--filter", "host=h2", "--filter", "capacity=8")
    assert ids(r) == {c["uuid"]}


def test_generic_and_named_filters_compose(cli):
    a, b, c, d = seed(cli)
    r = cli("unit", "list", "--category", "gpu", "--filter", "parent_uuid=null",
            "--filter", "host=h1")
    assert ids(r) == {a["uuid"]}
    r = cli("unit", "list", "--manufacturer", "acme", "--filter", "category=nic")
    assert r.code == 0, r
    assert r.json == []


def test_generic_filter_missing_equals_is_validation_error(cli):
    seed(cli)
    r = cli("unit", "list", "--filter", "category")
    assert_error(r, "validation_error")


def test_generic_filter_missing_equals_among_valid(cli):
    seed(cli)
    r = cli("unit", "list", "--filter", "host=h1", "--filter", "nonsense")
    assert_error(r, "validation_error")


def test_units_do_not_affect_blueprints(cli):
    make_unit(cli)
    r = cli("blueprint", "list")
    assert r.code == 0, r
    assert r.json == []
