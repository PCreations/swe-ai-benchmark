import json
import re

import pytest

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def bp(name="bp1", sets=None):
    if sets is None:
        sets = [{"resource_type": "gpu", "resource_count": 2}]
    return {"name": name, "requirement_sets": sets}


def assert_error(res, category):
    assert res.code == 1, res
    assert isinstance(res.json, dict), res
    assert res.json.get("error") == category, res
    assert "detail" in res.json, res


def detail_text(res):
    d = res.json["detail"]
    return d if isinstance(d, str) else json.dumps(d)


# ---------------- create ----------------

def test_create_returns_full_blueprint(forge):
    sets = [
        {"resource_type": "gpu", "resource_count": 4, "capabilities": ["cuda", "nvlink"]},
        {"resource_type": "cpu", "resource_count": 1},
    ]
    res = forge("create", stdin=bp("train", sets))
    assert res.code == 0, res
    body = res.json
    assert set(body.keys()) == {"uuid", "name", "requirement_sets", "created_at"}
    assert UUID_RE.match(body["uuid"])
    assert TS_RE.match(body["created_at"])
    assert body["name"] == "train"
    assert body["requirement_sets"] == sets


def test_create_omits_absent_optional_capabilities(forge):
    res = forge("create", stdin=bp("x", [{"resource_type": "gpu", "resource_count": 1}]))
    assert res.code == 0, res
    assert res.json["requirement_sets"] == [{"resource_type": "gpu", "resource_count": 1}]
    assert "capabilities" not in res.json["requirement_sets"][0]


def test_create_preserves_empty_capabilities(forge):
    sets = [{"resource_type": "gpu", "resource_count": 1, "capabilities": []}]
    res = forge("create", stdin=bp("x", sets))
    assert res.code == 0, res
    assert res.json["requirement_sets"] == sets


def test_create_ignores_extra_top_level_keys_and_caller_uuid(forge):
    payload = bp("x")
    payload["extra"] = "ignored"
    payload["uuid"] = "00000000-0000-4000-8000-000000000000"
    payload["created_at"] = "2000-01-01T00:00:00Z"
    res = forge("create", stdin=payload)
    assert res.code == 0, res
    assert "extra" not in res.json
    assert res.json["uuid"] != "00000000-0000-4000-8000-000000000000"
    assert res.json["created_at"] != "2000-01-01T00:00:00Z"
    assert UUID_RE.match(res.json["uuid"])


def test_create_unique_uuids(forge):
    a = forge("create", stdin=bp("a"))
    b = forge("create", stdin=bp("b"))
    assert a.code == 0 and b.code == 0
    assert a.json["uuid"] != b.json["uuid"]


def test_create_persists(forge):
    created = forge("create", stdin=bp("p")).json
    got = forge("get", created["uuid"])
    assert got.code == 0, got
    assert got.json == created


def test_create_conflict_on_duplicate_name(forge):
    assert forge("create", stdin=bp("dup")).code == 0
    res = forge("create", stdin=bp("dup", [{"resource_type": "cpu", "resource_count": 3}]))
    assert_error(res, "conflict")
    assert "dup" in detail_text(res)
    lst = forge("list")
    assert len(lst.json) == 1


def test_create_invalid_json(forge):
    res = forge("create", stdin="{not json")
    assert_error(res, "validation_error")
    assert forge("list").json == []


def test_create_non_object_input(forge):
    res = forge("create", stdin="[1,2]")
    assert_error(res, "validation_error")


@pytest.mark.parametrize(
    "payload",
    [
        {"requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": "", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": 5, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": None, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]},
        {"name": "x"},
        {"name": "x", "requirement_sets": []},
        {"name": "x", "requirement_sets": {"resource_type": "gpu", "resource_count": 1}},
        {"name": "x", "requirement_sets": "gpu"},
        {"name": "x", "requirement_sets": ["gpu"]},
        {"name": "x", "requirement_sets": [{"resource_count": 1}]},
        {"name": "x", "requirement_sets": [{"resource_type": 7, "resource_count": 1}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu"}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 0}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": -1}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1.5}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": "2"}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": True}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "capabilities": "cuda"}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "capabilities": ["a", 1]}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "capabilities": None}]},
        {"name": "x", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1, "color": "red"}]},
    ],
)
def test_create_validation_errors(forge, payload):
    res = forge("create", stdin=payload)
    assert_error(res, "validation_error")
    assert forge("list").json == []


def test_validation_does_not_conflict_check_first(forge):
    # invalid input with an existing name is still a validation error
    assert forge("create", stdin=bp("dup")).code == 0
    res = forge("create", stdin={"name": "dup", "requirement_sets": []})
    assert_error(res, "validation_error")


def test_validation_collects_all_errors(forge):
    payload = {
        "name": "",
        "requirement_sets": [
            {"resource_type": 1, "resource_count": 0, "capabilities": "x", "bogus_key": 1},
        ],
    }
    res = forge("create", stdin=payload)
    assert_error(res, "validation_error")
    text = detail_text(res)
    for field in ("name", "resource_type", "resource_count", "capabilities", "bogus_key"):
        assert field in text, (field, text)


def test_validation_collects_errors_across_sets(forge):
    payload = {
        "name": "x",
        "requirement_sets": [
            {"resource_type": "gpu", "resource_count": 1},
            {"resource_type": "gpu", "resource_count": 0},
            {"resource_type": "cpu", "resource_count": 1, "weird_key_a": 1},
        ],
    }
    res = forge("create", stdin=payload)
    assert_error(res, "validation_error")
    text = detail_text(res)
    assert "resource_count" in text
    assert "weird_key_a" in text


# ---------------- list ----------------

def test_list_empty(forge):
    res = forge("list")
    assert res.code == 0, res
    assert res.json == []


def test_list_returns_all_sorted(forge):
    names = ["zeta", "alpha", "mid", "beta"]
    created = {}
    for n in names:
        r = forge("create", stdin=bp(n))
        assert r.code == 0, r
        created[n] = r.json
    res = forge("list")
    assert res.code == 0, res
    assert len(res.json) == 4
    assert {b["name"] for b in res.json} == set(names)
    keys = [(b["created_at"], b["name"], b["uuid"]) for b in res.json]
    assert keys == sorted(keys)
    for b in res.json:
        assert b == created[b["name"]]


# ---------------- get ----------------

def test_get_existing(forge):
    a = forge("create", stdin=bp("a")).json
    forge("create", stdin=bp("b"))
    res = forge("get", a["uuid"])
    assert res.code == 0, res
    assert res.json == a


def test_get_not_found(forge):
    missing = "11111111-2222-4333-8444-555555555555"
    res = forge("get", missing)
    assert_error(res, "not_found")
    assert missing in detail_text(res)


# ---------------- delete ----------------

def test_delete_by_uuid(forge):
    a = forge("create", stdin=bp("a")).json
    b = forge("create", stdin=bp("b")).json
    res = forge("delete", a["uuid"])
    assert res.code == 0, res
    assert res.json == {"deleted": 1}
    assert_error(forge("get", a["uuid"]), "not_found")
    assert [x["uuid"] for x in forge("list").json] == [b["uuid"]]


def test_delete_by_uuid_not_found(forge):
    forge("create", stdin=bp("a"))
    missing = "11111111-2222-4333-8444-555555555555"
    res = forge("delete", missing)
    assert_error(res, "not_found")
    assert missing in detail_text(res)
    assert len(forge("list").json) == 1


def test_delete_twice_not_found(forge):
    a = forge("create", stdin=bp("a")).json
    assert forge("delete", a["uuid"]).code == 0
    assert_error(forge("delete", a["uuid"]), "not_found")


def test_name_reusable_after_delete(forge):
    a = forge("create", stdin=bp("a")).json
    assert forge("delete", a["uuid"]).code == 0
    r = forge("create", stdin=bp("a"))
    assert r.code == 0, r


def test_delete_by_names(forge):
    for n in ("a", "b", "c"):
        assert forge("create", stdin=bp(n)).code == 0
    res = forge("delete", "--names", "a,c")
    assert res.code == 0, res
    assert res.json == {"deleted": 2}
    assert [x["name"] for x in forge("list").json] == ["b"]


def test_delete_by_single_name(forge):
    assert forge("create", stdin=bp("only")).code == 0
    res = forge("delete", "--names", "only")
    assert res.code == 0, res
    assert res.json == {"deleted": 1}
    assert forge("list").json == []


def test_delete_by_names_atomic(forge):
    for n in ("a", "b"):
        assert forge("create", stdin=bp(n)).code == 0
    res = forge("delete", "--names", "a,ghost1,b,ghost2")
    assert_error(res, "not_found")
    text = detail_text(res)
    assert "ghost1" in text and "ghost2" in text
    assert sorted(x["name"] for x in forge("list").json) == ["a", "b"]


def test_delete_by_names_empty_member_unresolved(forge):
    for n in ("a", "b"):
        assert forge("create", stdin=bp(n)).code == 0
    res = forge("delete", "--names", "a,,b")
    assert_error(res, "not_found")
    assert sorted(x["name"] for x in forge("list").json) == ["a", "b"]


def test_delete_by_names_trailing_comma_unresolved(forge):
    assert forge("create", stdin=bp("a")).code == 0
    res = forge("delete", "--names", "a,")
    assert_error(res, "not_found")
    assert [x["name"] for x in forge("list").json] == ["a"]


# ---------------- persistence across data dirs ----------------

def test_data_dirs_are_isolated(tmp_path):
    import subprocess, sys
    from pathlib import Path
    FORGE = Path(__file__).resolve().parents[2] / "forge.py"

    def run(d, *args, stdin=""):
        p = subprocess.run(
            [sys.executable, str(FORGE), "--data-dir", str(d), "blueprint", *args],
            input=stdin, capture_output=True, text=True, timeout=30,
        )
        return p

    d1, d2 = tmp_path / "d1", tmp_path / "d2"
    p = run(d1, "create", stdin=json.dumps(bp("a")))
    assert p.returncode == 0, p
    from conftest import unwrap
    assert unwrap(json.loads(run(d2, "list").stdout)) == []
    assert len(unwrap(json.loads(run(d1, "list").stdout))) == 1
