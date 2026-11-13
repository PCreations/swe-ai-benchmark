from conftest import assert_error, detail_text, simple_bp

MISSING_UUID = "12345678-1234-4234-8234-123456789abc"


def sort_key(b):
    return (b["created_at"], b["name"], b["uuid"])


# ---------- list ----------

def test_list_empty(forge):
    r = forge.blueprint("list")
    assert r.returncode == 0, r
    assert r.json == []


def test_list_returns_all_with_full_fields(forge):
    a = forge.create_ok(simple_bp("alpha", capabilities=["c1"]))
    b = forge.create_ok(simple_bp("beta"))
    r = forge.blueprint("list")
    assert r.returncode == 0, r
    assert isinstance(r.json, list)
    by_uuid = {x["uuid"]: x for x in r.json}
    assert by_uuid == {a["uuid"]: a, b["uuid"]: b}


def test_list_ordering(forge):
    names = ["m", "c", "x", "a", "q", "b"]
    for n in names:
        forge.create_ok(simple_bp(n))
    r = forge.blueprint("list")
    assert r.returncode == 0, r
    assert len(r.json) == len(names)
    assert r.json == sorted(r.json, key=sort_key)


def test_list_persists_across_invocations_and_survives_failed_ops(forge):
    forge.create_ok(simple_bp("keep"))
    forge.create(simple_bp("keep"))  # conflict
    forge.blueprint("delete", MISSING_UUID)
    forge.blueprint("delete", "--names", "keep,nope")
    r = forge.blueprint("list")
    assert [b["name"] for b in r.json] == ["keep"]


# ---------- get ----------

def test_get_existing(forge):
    bp = forge.create_ok({
        "name": "getme",
        "requirement_sets": [
            {"resource_type": "fpga", "resource_count": 2, "capabilities": ["x", "y"]},
            {"resource_type": "nic", "resource_count": 1},
        ],
    })
    r = forge.blueprint("get", bp["uuid"])
    assert r.returncode == 0, r
    assert r.json == bp


def test_get_not_found(forge):
    forge.create_ok(simple_bp("other"))
    r = forge.blueprint("get", MISSING_UUID)
    assert_error(r, "not_found")
    assert MISSING_UUID in detail_text(r)


def test_get_not_found_non_uuid_identifier(forge):
    r = forge.blueprint("get", "no-such-thing")
    assert r.returncode == 1, r
    # Revision negotiation: name lookup at the default revision 1.0 is gated.
    assert r.json["error"] in ("not_found", "validation_error", "revision_too_low")
    if r.json["error"] == "not_found":
        assert "no-such-thing" in detail_text(r)
    r = forge.blueprint("get", "no-such-thing", "--revision", "1.2")
    assert r.returncode == 1, r
    assert r.json["error"] == "not_found"
    assert "no-such-thing" in detail_text(r)


# ---------- delete by uuid ----------

def test_delete_by_uuid(forge):
    a = forge.create_ok(simple_bp("a"))
    b = forge.create_ok(simple_bp("b"))
    r = forge.blueprint("delete", a["uuid"])
    assert r.returncode == 0, r
    assert r.json == {"deleted": 1}
    assert_error(forge.blueprint("get", a["uuid"]), "not_found")
    assert [x["uuid"] for x in forge.blueprint("list").json] == [b["uuid"]]


def test_delete_by_uuid_not_found(forge):
    forge.create_ok(simple_bp("a"))
    r = forge.blueprint("delete", MISSING_UUID)
    assert_error(r, "not_found")
    assert MISSING_UUID in detail_text(r)
    assert len(forge.blueprint("list").json) == 1


def test_delete_twice_second_not_found(forge):
    a = forge.create_ok(simple_bp("a"))
    assert forge.blueprint("delete", a["uuid"]).json == {"deleted": 1}
    assert_error(forge.blueprint("delete", a["uuid"]), "not_found")


def test_name_reusable_after_delete(forge):
    a = forge.create_ok(simple_bp("reuse"))
    forge.blueprint("delete", a["uuid"])
    b = forge.create_ok(simple_bp("reuse"))
    assert b["uuid"] != a["uuid"]


# ---------- delete by names ----------

def test_delete_by_names(forge):
    forge.create_ok(simple_bp("one"))
    forge.create_ok(simple_bp("two"))
    three = forge.create_ok(simple_bp("three"))
    r = forge.blueprint("delete", "--names", "one,two")
    assert r.returncode == 0, r
    assert r.json == {"deleted": 2}
    assert [x["uuid"] for x in forge.blueprint("list").json] == [three["uuid"]]


def test_delete_by_single_name(forge):
    forge.create_ok(simple_bp("solo"))
    r = forge.blueprint("delete", "--names", "solo")
    assert r.returncode == 0, r
    assert r.json == {"deleted": 1}
    assert forge.blueprint("list").json == []


def test_delete_by_names_atomic_failure(forge):
    forge.create_ok(simple_bp("one"))
    forge.create_ok(simple_bp("two"))
    r = forge.blueprint("delete", "--names", "one,ghost,two,phantom")
    assert_error(r, "not_found")
    text = detail_text(r)
    assert "ghost" in text and "phantom" in text, r
    names = sorted(b["name"] for b in forge.blueprint("list").json)
    assert names == ["one", "two"]


def test_delete_by_names_empty_member_unresolved(forge):
    forge.create_ok(simple_bp("one"))
    forge.create_ok(simple_bp("two"))
    r = forge.blueprint("delete", "--names", "one,,two")
    assert_error(r, "not_found")
    names = sorted(b["name"] for b in forge.blueprint("list").json)
    assert names == ["one", "two"]


def test_delete_by_names_trailing_comma_unresolved(forge):
    forge.create_ok(simple_bp("one"))
    r = forge.blueprint("delete", "--names", "one,")
    assert_error(r, "not_found")
    assert [b["name"] for b in forge.blueprint("list").json] == ["one"]


def test_delete_by_names_all_missing(forge):
    r = forge.blueprint("delete", "--names", "nope")
    assert_error(r, "not_found")
    assert "nope" in detail_text(r)
