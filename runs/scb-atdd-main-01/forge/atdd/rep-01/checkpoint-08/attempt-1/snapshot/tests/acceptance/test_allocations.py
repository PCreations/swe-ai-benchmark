import json
import re
import subprocess
import sys

import pytest

from conftest import FORGE, legacy_view

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
ALLOC_KEYS = {
    "uuid",
    "blueprint_name",
    "requirement_set_index",
    "binding_status",
    "assignment_id",
    "created_at",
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


def make_bp(cli, name, rs):
    r = cli("blueprint", "create", stdin={"name": name, "requirement_sets": rs})
    assert r.code == 0, r
    return r.json


def alloc_create(cli, name):
    r = cli("allocation", "create", stdin={"blueprint_name": name})
    assert r.code == 0, r
    assert isinstance(r.json, list), r
    return r.json


def assert_error(r, category):
    assert r.code == 1, r
    assert isinstance(r.json, dict), r
    assert r.json.get("error") == category, r


def rs(caps=None, rtype="gpu", count=1):
    d = {"resource_type": rtype, "resource_count": count}
    if caps is not None:
        d["capabilities"] = caps
    return d


def list_key(a):
    return (a["created_at"], a["uuid"])


# ---------- create ----------

def test_create_single_set_record_shape(cli):
    make_bp(cli, "train", [rs(["cuda"])])
    out = alloc_create(cli, "train")
    assert len(out) == 1
    a = out[0]
    assert set(a.keys()) == ALLOC_KEYS
    assert UUID_RE.match(a["uuid"])
    assert TS_RE.match(a["created_at"])
    assert a["blueprint_name"] == "train"
    assert a["requirement_set_index"] == 0
    assert a["binding_status"] == "unbound"
    assert a["assignment_id"] is None


def test_create_one_allocation_per_set_in_order(cli):
    make_bp(cli, "multi", [rs(rtype="a"), rs(rtype="b", caps=[]), rs(rtype="c", caps=["x"])])
    out = alloc_create(cli, "multi")
    assert [a["requirement_set_index"] for a in out] == [0, 1, 2]
    assert all(a["blueprint_name"] == "multi" for a in out)
    assert len({a["uuid"] for a in out}) == 3


def test_create_type_a_doubles(cli):
    make_bp(cli, "ta", [rs(["category=TYPE_A"])])
    out = alloc_create(cli, "ta")
    assert len(out) == 2
    assert out[0]["uuid"] != out[1]["uuid"]
    for a in out:
        assert UUID_RE.match(a["uuid"])
    strip = [{k: v for k, v in a.items() if k != "uuid"} for a in out]
    assert strip[0] == strip[1]
    assert strip[0]["requirement_set_index"] == 0
    assert strip[0]["binding_status"] == "unbound"
    assert strip[0]["assignment_id"] is None


def test_create_mixed_expansion_order(cli):
    make_bp(
        cli,
        "mix",
        [
            rs(["fast"]),
            rs(["foo", "category=TYPE_A", "bar"]),
            rs(),
            rs(["category=TYPE_A"]),
        ],
    )
    out = alloc_create(cli, "mix")
    assert [a["requirement_set_index"] for a in out] == [0, 1, 1, 2, 3, 3]
    assert len({a["uuid"] for a in out}) == 6


def test_create_type_a_requires_exact_string(cli):
    make_bp(
        cli,
        "near",
        [
            rs(["category=type_a"]),
            rs(["category=TYPE_B"]),
            rs(["category=TYPE_A "]),
            rs(["category = TYPE_A"]),
            rs(["TYPE_A"]),
            rs(["xcategory=TYPE_A"]),
        ],
    )
    out = alloc_create(cli, "near")
    assert [a["requirement_set_index"] for a in out] == [0, 1, 2, 3, 4, 5]


def test_create_type_a_listed_twice_still_two(cli):
    make_bp(cli, "dup", [rs(["category=TYPE_A", "category=TYPE_A"])])
    out = alloc_create(cli, "dup")
    assert len(out) == 2


def test_create_shares_created_at(cli):
    make_bp(cli, "many", [rs(["category=TYPE_A"]) for _ in range(5)] + [rs() for _ in range(5)])
    out = alloc_create(cli, "many")
    assert len(out) == 15
    assert len({a["created_at"] for a in out}) == 1


def test_create_ignores_extra_payload_keys(cli):
    make_bp(cli, "x", [rs()])
    r = cli("allocation", "create", stdin={"blueprint_name": "x", "foo": 1, "uuid": "abc"})
    assert r.code == 0, r
    assert len(r.json) == 1
    assert set(r.json[0].keys()) == ALLOC_KEYS
    assert r.json[0]["uuid"] != "abc"


def test_create_repeated_produces_new_allocations(cli):
    make_bp(cli, "x", [rs()])
    a = alloc_create(cli, "x")
    b = alloc_create(cli, "x")
    assert a[0]["uuid"] != b[0]["uuid"]
    lst = cli("allocation", "list")
    assert lst.code == 0, lst
    assert len(lst.json) == 2


# ---------- create errors ----------

@pytest.mark.parametrize(
    "payload",
    [
        [],
        ["x"],
        "x",
        5,
        None,
        {},
        {"name": "x"},
        {"blueprint_name": ""},
        {"blueprint_name": 5},
        {"blueprint_name": None},
        {"blueprint_name": ["x"]},
        {"blueprint_name": {"n": "x"}},
        {"blueprint_name": True},
    ],
)
def test_create_validation_errors(cli, payload):
    make_bp(cli, "x", [rs()])
    r = cli("allocation", "create", stdin=json.dumps(payload))
    assert_error(r, "validation_error")
    lst = cli("allocation", "list")
    assert lst.code == 0, lst
    assert lst.json == []


def test_create_invalid_json_validation_error(cli):
    r = cli("allocation", "create", stdin="{not json")
    assert_error(r, "validation_error")


def test_create_unknown_blueprint_not_found(cli):
    make_bp(cli, "x", [rs()])
    r = cli("allocation", "create", stdin={"blueprint_name": "y"})
    assert_error(r, "not_found")
    lst = cli("allocation", "list")
    assert lst.json == []


def test_create_not_found_with_no_data(cli):
    r = cli("allocation", "create", stdin={"blueprint_name": "nothing"})
    assert_error(r, "not_found")


def test_create_blueprint_name_case_sensitive(cli):
    make_bp(cli, "Train", [rs()])
    r = cli("allocation", "create", stdin={"blueprint_name": "train"})
    assert_error(r, "not_found")


def test_create_after_blueprint_deleted_not_found(cli):
    bp = make_bp(cli, "gone", [rs()])
    d = cli("blueprint", "delete", bp["uuid"])
    assert d.code == 0, d
    r = cli("allocation", "create", stdin={"blueprint_name": "gone"})
    assert_error(r, "not_found")


# ---------- list ----------

def test_list_empty(cli):
    r = cli("allocation", "list")
    assert r.code == 0, r
    assert r.json == []


def test_list_returns_all_sorted(cli):
    make_bp(cli, "a", [rs(["category=TYPE_A"]), rs(), rs()])
    make_bp(cli, "b", [rs(), rs(["category=TYPE_A"])])
    created = alloc_create(cli, "a") + alloc_create(cli, "b") + alloc_create(cli, "a")
    r = cli("allocation", "list")
    assert r.code == 0, r
    assert len(r.json) == len(created) == 11
    assert r.json == sorted(created, key=list_key)


def test_list_ties_broken_by_uuid(cli):
    make_bp(cli, "t", [rs(["category=TYPE_A"]) for _ in range(4)] + [rs() for _ in range(4)])
    created = alloc_create(cli, "t")
    r = cli("allocation", "list")
    assert r.code == 0, r
    assert [a["uuid"] for a in r.json] == sorted(a["uuid"] for a in created)


def test_list_status_filter(cli):
    make_bp(cli, "a", [rs(), rs(["category=TYPE_A"])])
    created = alloc_create(cli, "a")
    r = cli("allocation", "list", "--status", "unbound")
    assert r.code == 0, r
    assert r.json == sorted(created, key=list_key)
    r = cli("allocation", "list", "--status", "bound")
    assert r.code == 0, r
    assert r.json == []


def test_list_status_filter_exact_match(cli):
    make_bp(cli, "a", [rs()])
    alloc_create(cli, "a")
    r = cli("allocation", "list", "--status", "UNBOUND")
    assert r.code == 0, r
    assert r.json == []


def test_list_assignment_filter_no_match(cli):
    make_bp(cli, "a", [rs(), rs()])
    alloc_create(cli, "a")
    r = cli("allocation", "list", "--assignment", "asg-1")
    assert r.code == 0, r
    assert r.json == []


def test_list_filters_compose(cli):
    make_bp(cli, "a", [rs(), rs()])
    alloc_create(cli, "a")
    r = cli("allocation", "list", "--assignment", "asg-1", "--status", "unbound")
    assert r.code == 0, r
    assert r.json == []
    r = cli("allocation", "list", "--status", "unbound", "--assignment", "asg-1")
    assert r.code == 0, r
    assert r.json == []


def test_list_unaffected_by_blueprint_listing(cli):
    make_bp(cli, "a", [rs()])
    alloc_create(cli, "a")
    bl = cli("blueprint", "list")
    assert bl.code == 0, bl
    assert len(bl.json) == 1
    assert bl.json[0]["name"] == "a"


# ---------- get ----------

def test_get_returns_allocation(cli):
    make_bp(cli, "a", [rs(), rs(["category=TYPE_A"])])
    created = alloc_create(cli, "a")
    for a in created:
        r = cli("allocation", "get", a["uuid"])
        assert r.code == 0, r
        assert r.json == a


def test_get_unknown_not_found(cli):
    make_bp(cli, "a", [rs()])
    alloc_create(cli, "a")
    r = cli("allocation", "get", "00000000-0000-4000-8000-000000000000")
    assert_error(r, "not_found")


def test_get_unknown_with_no_data(cli):
    r = cli("allocation", "get", "nope")
    assert_error(r, "not_found")


def test_get_blueprint_uuid_is_not_allocation(cli):
    bp = make_bp(cli, "a", [rs()])
    alloc_create(cli, "a")
    r = cli("allocation", "get", bp["uuid"])
    assert_error(r, "not_found")
