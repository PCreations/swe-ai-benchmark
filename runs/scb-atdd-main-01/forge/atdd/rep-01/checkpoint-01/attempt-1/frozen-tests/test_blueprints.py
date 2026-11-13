import json
import re

import pytest

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def bp(name, rs=None):
    if rs is None:
        rs = [{"resource_type": "gpu", "resource_count": 2}]
    return {"name": name, "requirement_sets": rs}


def assert_error(r, category):
    assert r.code == 1, r
    assert isinstance(r.json, dict), r
    assert r.json.get("error") == category, r
    assert "detail" in r.json, r


def detail_text(r):
    d = r.json["detail"]
    return d if isinstance(d, str) else json.dumps(d)


def create_ok(forge, payload):
    r = forge("create", stdin=payload)
    assert r.code == 0, r
    assert isinstance(r.json, dict), r
    return r.json


# ---------- create ----------

def test_create_returns_full_blueprint(forge):
    rs = [
        {"resource_type": "gpu", "resource_count": 4, "capabilities": ["cuda", "fp16"]},
        {"resource_type": "cpu", "resource_count": 1},
    ]
    out = create_ok(forge, bp("train", rs))
    assert set(out.keys()) == {"uuid", "name", "requirement_sets", "created_at"}
    assert UUID_RE.match(out["uuid"])
    assert TS_RE.match(out["created_at"])
    assert out["name"] == "train"
    assert out["requirement_sets"] == rs


def test_create_omits_absent_optional_fields(forge):
    out = create_ok(forge, bp("a", [{"resource_type": "cpu", "resource_count": 3}]))
    assert out["requirement_sets"] == [{"resource_type": "cpu", "resource_count": 3}]
    assert "capabilities" not in out["requirement_sets"][0]


def test_create_preserves_empty_capabilities(forge):
    rs = [{"resource_type": "cpu", "resource_count": 1, "capabilities": []}]
    out = create_ok(forge, bp("a", rs))
    assert out["requirement_sets"] == rs


def test_create_preserves_requirement_set_order(forge):
    rs = [{"resource_type": t, "resource_count": i + 1} for i, t in enumerate(["z", "a", "m", "b"])]
    out = create_ok(forge, bp("ordered", rs))
    assert [s["resource_type"] for s in out["requirement_sets"]] == ["z", "a", "m", "b"]
    got = forge("get", out["uuid"])
    assert [s["resource_type"] for s in got.json["requirement_sets"]] == ["z", "a", "m", "b"]


def test_create_ignores_extra_top_level_keys_and_caller_uuid(forge):
    payload = bp("x")
    payload["uuid"] = "00000000-0000-4000-8000-000000000000"
    payload["created_at"] = "2000-01-01T00:00:00Z"
    payload["foo"] = "bar"
    out = create_ok(forge, payload)
    assert set(out.keys()) == {"uuid", "name", "requirement_sets", "created_at"}
    assert out["uuid"] != "00000000-0000-4000-8000-000000000000"
    assert out["created_at"] != "2000-01-01T00:00:00Z"
    assert UUID_RE.match(out["uuid"])


def test_create_assigns_distinct_uuids(forge):
    a = create_ok(forge, bp("a"))
    b = create_ok(forge, bp("b"))
    assert a["uuid"] != b["uuid"]


def test_create_duplicate_name_conflict(forge):
    create_ok(forge, bp("dup-name"))
    r = forge("create", stdin=bp("dup-name", [{"resource_type": "cpu", "resource_count": 9}]))
    assert_error(r, "conflict")
    assert "dup-name" in detail_text(r)
    lst = forge("list")
    assert len(lst.json) == 1


def test_create_persists_across_invocations(forge):
    out = create_ok(forge, bp("persist"))
    got = forge("get", out["uuid"])
    assert got.code == 0, got
    assert got.json == out


# ---------- validation ----------

def test_create_invalid_json(forge):
    r = forge("create", stdin="{not json")
    assert_error(r, "validation_error")


def test_create_empty_stdin(forge):
    r = forge("create", stdin="")
    assert_error(r, "validation_error")


@pytest.mark.parametrize("payload", [[], "str", 5, None])
def test_create_non_object_input(forge, payload):
    r = forge("create", stdin=json.dumps(payload))
    assert_error(r, "validation_error")


@pytest.mark.parametrize(
    "payload",
    [
        {"requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": "", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": 5, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": None, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
    ],
    ids=["missing", "empty", "int", "null"],
)
def test_create_invalid_name(forge, payload):
    r = forge("create", stdin=payload)
    assert_error(r, "validation_error")
    assert "name" in detail_text(r)


@pytest.mark.parametrize(
    "rs",
    [None, [], {}, "gpu", ["notanobject"]],
    ids=["null", "empty", "object", "string", "non-object-member"],
)
def test_create_invalid_requirement_sets(forge, rs):
    r = forge("create", stdin={"name": "n", "requirement_sets": rs})
    assert_error(r, "validation_error")


def test_create_missing_requirement_sets(forge):
    r = forge("create", stdin={"name": "n"})
    assert_error(r, "validation_error")
    assert "requirement_sets" in detail_text(r)


@pytest.mark.parametrize(
    "rset,field",
    [
        ({"resource_count": 1}, "resource_type"),
        ({"resource_type": 7, "resource_count": 1}, "resource_type"),
        ({"resource_type": None, "resource_count": 1}, "resource_type"),
        ({"resource_type": "gpu"}, "resource_count"),
        ({"resource_type": "gpu", "resource_count": 0}, "resource_count"),
        ({"resource_type": "gpu", "resource_count": -1}, "resource_count"),
        ({"resource_type": "gpu", "resource_count": 1.5}, "resource_count"),
        ({"resource_type": "gpu", "resource_count": "2"}, "resource_count"),
        ({"resource_type": "gpu", "resource_count": True}, "resource_count"),
        ({"resource_type": "gpu", "resource_count": None}, "resource_count"),
        ({"resource_type": "gpu", "resource_count": 1, "capabilities": "cuda"}, "capabilities"),
        ({"resource_type": "gpu", "resource_count": 1, "capabilities": [1]}, "capabilities"),
        ({"resource_type": "gpu", "resource_count": 1, "capabilities": ["a", None]}, "capabilities"),
        ({"resource_type": "gpu", "resource_count": 1, "capabilities": None}, "capabilities"),
        ({"resource_type": "gpu", "resource_count": 1, "vendor": "acme"}, "vendor"),
    ],
)
def test_create_invalid_requirement_set(forge, rset, field):
    r = forge("create", stdin=bp("n", [rset]))
    assert_error(r, "validation_error")
    assert field in detail_text(r)
    assert forge("list").json == []


def test_create_validation_collects_all_errors(forge):
    payload = {
        "name": "",
        "requirement_sets": [
            {"resource_type": 1, "resource_count": 1},
            {"resource_type": "gpu", "resource_count": 0, "bogus_key": 1},
            {"resource_type": "gpu", "resource_count": 1, "capabilities": [3]},
        ],
    }
    r = forge("create", stdin=payload)
    assert_error(r, "validation_error")
    text = detail_text(r)
    for token in ["name", "resource_type", "resource_count", "bogus_key", "capabilities"]:
        assert token in text, (token, text)


def test_validation_precedes_conflict(forge):
    create_ok(forge, bp("taken"))
    r = forge("create", stdin=bp("taken", [{"resource_type": "gpu", "resource_count": 0}]))
    assert_error(r, "validation_error")


def test_invalid_create_not_persisted(forge):
    forge("create", stdin=bp("bad", [{"resource_type": "gpu", "resource_count": 0}]))
    assert forge("list").json == []
    # name is still available
    create_ok(forge, bp("bad"))


# ---------- list ----------

def test_list_empty(forge):
    r = forge("list")
    assert r.code == 0, r
    assert r.json == []


def test_list_returns_all_in_order(forge):
    names = ["delta", "alpha", "charlie", "bravo", "alpha2"]
    created = {n: create_ok(forge, bp(n)) for n in names}
    r = forge("list")
    assert r.code == 0, r
    assert isinstance(r.json, list)
    assert len(r.json) == len(names)
    assert {b["name"] for b in r.json} == set(names)
    for b in r.json:
        assert b == created[b["name"]]
    keys = [(b["created_at"], b["name"], b["uuid"]) for b in r.json]
    assert keys == sorted(keys)


def test_list_after_delete(forge):
    a = create_ok(forge, bp("a"))
    create_ok(forge, bp("b"))
    forge("delete", a["uuid"])
    r = forge("list")
    assert [b["name"] for b in r.json] == ["b"]


# ---------- get ----------

def test_get_existing(forge):
    a = create_ok(forge, bp("a"))
    b = create_ok(forge, bp("b", [{"resource_type": "fpga", "resource_count": 1, "capabilities": ["x"]}]))
    r = forge("get", b["uuid"])
    assert r.code == 0, r
    assert r.json == b
    assert forge("get", a["uuid"]).json == a


def test_get_not_found(forge):
    create_ok(forge, bp("a"))
    missing = "12345678-1234-4234-8234-123456789abc"
    r = forge("get", missing)
    assert_error(r, "not_found")
    assert missing in detail_text(r)


def test_get_not_found_on_empty_store(forge):
    missing = "abcdefab-cdef-4abc-8def-abcdefabcdef"
    r = forge("get", missing)
    assert_error(r, "not_found")
    assert missing in detail_text(r)


# ---------- delete by uuid ----------

def test_delete_by_uuid(forge):
    a = create_ok(forge, bp("a"))
    b = create_ok(forge, bp("b"))
    r = forge("delete", a["uuid"])
    assert r.code == 0, r
    assert r.json == {"deleted": 1}
    assert_error(forge("get", a["uuid"]), "not_found")
    assert forge("get", b["uuid"]).json == b


def test_delete_by_uuid_not_found(forge):
    missing = "12345678-1234-4234-8234-123456789abc"
    r = forge("delete", missing)
    assert_error(r, "not_found")
    assert missing in detail_text(r)


def test_delete_twice_not_found(forge):
    a = create_ok(forge, bp("a"))
    assert forge("delete", a["uuid"]).json == {"deleted": 1}
    r = forge("delete", a["uuid"])
    assert_error(r, "not_found")


def test_name_reusable_after_delete(forge):
    a = create_ok(forge, bp("reuse"))
    forge("delete", a["uuid"])
    b = create_ok(forge, bp("reuse"))
    assert b["uuid"] != a["uuid"]


# ---------- delete --names ----------

def test_delete_names_success(forge):
    for n in ["a", "b", "c"]:
        create_ok(forge, bp(n))
    r = forge("delete", "--names", "a,c")
    assert r.code == 0, r
    assert r.json == {"deleted": 2}
    assert [b["name"] for b in forge("list").json] == ["b"]


def test_delete_names_single(forge):
    create_ok(forge, bp("only"))
    r = forge("delete", "--names", "only")
    assert r.code == 0, r
    assert r.json == {"deleted": 1}
    assert forge("list").json == []


def test_delete_names_atomic_on_missing(forge):
    for n in ["a", "b"]:
        create_ok(forge, bp(n))
    r = forge("delete", "--names", "a,ghost,b,phantom")
    assert_error(r, "not_found")
    text = detail_text(r)
    assert "ghost" in text
    assert "phantom" in text
    assert sorted(b["name"] for b in forge("list").json) == ["a", "b"]


def test_delete_names_empty_member_unresolved(forge):
    for n in ["a", "b"]:
        create_ok(forge, bp(n))
    r = forge("delete", "--names", "a,,b")
    assert_error(r, "not_found")
    assert sorted(b["name"] for b in forge("list").json) == ["a", "b"]


def test_delete_names_trailing_comma_unresolved(forge):
    create_ok(forge, bp("a"))
    r = forge("delete", "--names", "a,")
    assert_error(r, "not_found")
    assert [b["name"] for b in forge("list").json] == ["a"]


def test_delete_names_all_missing(forge):
    r = forge("delete", "--names", "nope")
    assert_error(r, "not_found")
    assert "nope" in detail_text(r)
