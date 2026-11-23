from conftest import assert_error, detail_text


def payload(name):
    return {"name": name, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


MISSING_UUID = "11111111-2222-4333-8444-555555555555"


def sort_key(bp):
    return (bp["created_at"], bp["name"], bp["uuid"])


# ---------- list ----------

def test_list_empty(forge):
    r = forge.run("list")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == []


def test_list_returns_all_in_defined_order(forge):
    created = [forge.create_ok(payload(n)) for n in ("charlie", "alpha", "bravo", "delta")]
    r = forge.run("list")
    assert r.returncode == 0
    lst = r.json
    assert isinstance(lst, list)
    assert sorted(lst, key=sort_key) == lst
    assert sorted(lst, key=sort_key) == sorted(created, key=sort_key)


def test_list_items_match_get(forge):
    bp = forge.create_ok({"name": "full", "requirement_sets": [
        {"resource_type": "gpu", "resource_count": 4, "capabilities": ["a", "b"]},
        {"resource_type": "nic", "resource_count": 1},
    ]})
    assert forge.run("list").json == [bp]


# ---------- get ----------

def test_get_existing(forge):
    bp = forge.create_ok(payload("g"))
    forge.create_ok(payload("other"))
    r = forge.run("get", bp["uuid"])
    assert r.returncode == 0
    assert r.json == bp


def test_get_not_found(forge):
    forge.create_ok(payload("g"))
    r = forge.run("get", MISSING_UUID)
    body = assert_error(r, "not_found")
    assert MISSING_UUID in detail_text(body)


def test_get_not_found_arbitrary_identifier(forge):
    # Non-UUID identifiers are name lookups, gated at revision 1.2.
    r = forge.run("get", "not-a-uuid", "--revision", "1.2")
    body = assert_error(r, "not_found")
    assert "not-a-uuid" in detail_text(body)


# ---------- delete by uuid ----------

def test_delete_by_uuid(forge):
    a = forge.create_ok(payload("a"))
    b = forge.create_ok(payload("b"))
    r = forge.run("delete", a["uuid"])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"deleted": 1}
    assert_error(forge.run("get", a["uuid"]), "not_found")
    assert forge.run("list").json == [b]


def test_delete_by_uuid_not_found(forge):
    a = forge.create_ok(payload("a"))
    r = forge.run("delete", MISSING_UUID)
    body = assert_error(r, "not_found")
    assert MISSING_UUID in detail_text(body)
    assert forge.run("list").json == [a]


def test_delete_twice_second_not_found(forge):
    a = forge.create_ok(payload("a"))
    assert forge.run("delete", a["uuid"]).json == {"deleted": 1}
    assert_error(forge.run("delete", a["uuid"]), "not_found")


def test_name_reusable_after_delete(forge):
    a = forge.create_ok(payload("reuse"))
    forge.run("delete", a["uuid"])
    b = forge.create_ok(payload("reuse"))
    assert b["uuid"] != a["uuid"]


# ---------- delete by names ----------

def test_delete_by_names(forge):
    a = forge.create_ok(payload("a"))
    forge.create_ok(payload("b"))
    forge.create_ok(payload("c"))
    r = forge.run("delete", "--names", "c,b")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"deleted": 2}
    assert forge.run("list").json == [a]


def test_delete_by_single_name(forge):
    forge.create_ok(payload("solo"))
    r = forge.run("delete", "--names", "solo")
    assert r.returncode == 0
    assert r.json == {"deleted": 1}
    assert forge.run("list").json == []


def test_delete_by_names_atomic_on_missing(forge):
    forge.create_ok(payload("a"))
    forge.create_ok(payload("b"))
    before = forge.run("list").json
    r = forge.run("delete", "--names", "a,ghost,b,phantom")
    body = assert_error(r, "not_found")
    text = detail_text(body)
    assert "ghost" in text
    assert "phantom" in text
    assert forge.run("list").json == before


def test_delete_by_names_empty_member_is_unresolved(forge):
    forge.create_ok(payload("a"))
    forge.create_ok(payload("b"))
    before = forge.run("list").json
    r = forge.run("delete", "--names", "a,,b")
    assert_error(r, "not_found")
    assert forge.run("list").json == before


def test_delete_by_names_trailing_comma_is_unresolved(forge):
    forge.create_ok(payload("a"))
    r = forge.run("delete", "--names", "a,")
    assert_error(r, "not_found")
    assert len(forge.run("list").json) == 1


def test_delete_by_names_empty_string_is_unresolved(forge):
    forge.create_ok(payload("a"))
    r = forge.run("delete", "--names", "")
    assert_error(r, "not_found")
    assert len(forge.run("list").json) == 1


def test_delete_by_names_all_missing(forge):
    r = forge.run("delete", "--names", "x,y")
    body = assert_error(r, "not_found")
    text = detail_text(body)
    assert "x" in text and "y" in text
