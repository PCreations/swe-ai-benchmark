"""Acceptance tests reproducing QA round 1 findings.

Tie-break scenarios: two blueprints cannot be made to share a ``created_at``
(nor a name) deterministically through ``create`` alone, so these tests create
blueprints through the CLI and then edit the persisted state in the data
directory. QA's scenarios failed with ``TypeError: string indices must be
integers`` while iterating the persisted records, i.e. they expect the data
directory to hold a JSON file whose top-level value is the array of blueprint
records. These tests rely on that same persisted layout.
"""
import json
from pathlib import Path

from conftest import assert_error, detail_text

SHARED_TS = "2024-05-01T12:00:00Z"


def payload(name):
    return {"name": name, "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


def store_file(forge):
    files = [p for p in Path(forge.data_dir).iterdir()
             if p.is_file() and p.suffix == ".json"]
    assert len(files) == 1, files
    return files[0]


def load_records(forge):
    path = store_file(forge)
    records = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(records, list), (
        f"persisted store must be a JSON array of blueprint records, got {type(records).__name__}"
    )
    for rec in records:
        assert isinstance(rec, dict), rec
    return path, records


def save_records(path, records):
    path.write_text(json.dumps(records), encoding="utf-8")


def test_list_name_tiebreak_when_created_at_collides(forge):
    forge.create_ok(payload("zulu"))
    forge.create_ok(payload("alpha"))
    forge.create_ok(payload("mike"))
    path, records = load_records(forge)
    assert len(records) == 3
    for rec in records:
        rec["created_at"] = SHARED_TS
    save_records(path, records)

    r = forge.run("list")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert [bp["name"] for bp in r.json] == ["alpha", "mike", "zulu"]
    assert all(bp["created_at"] == SHARED_TS for bp in r.json)


def test_list_uuid_tiebreak_when_created_at_and_name_collide(forge):
    forge.create_ok(payload("first"))
    forge.create_ok(payload("second"))
    forge.create_ok(payload("third"))
    path, records = load_records(forge)
    assert len(records) == 3
    uuids = [
        "ffffffff-ffff-4fff-bfff-ffffffffffff",
        "00000000-0000-4000-8000-000000000000",
        "88888888-8888-4888-8888-888888888888",
    ]
    for rec, u in zip(records, uuids):
        rec["created_at"] = SHARED_TS
        rec["name"] = "same"
        rec["uuid"] = u
    save_records(path, records)

    r = forge.run("list")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert [bp["uuid"] for bp in r.json] == sorted(uuids)


def test_create_rejects_empty_name_string_detail(forge):
    r = forge.create({"name": "", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]})
    body = assert_error(r, "validation_error")
    assert "name must be a non-empty string" in detail_text(body), body


def test_create_rejects_empty_requirement_sets_detail(forge):
    r = forge.create({"name": "x", "requirement_sets": []})
    body = assert_error(r, "validation_error")
    assert "requirement_sets must be a non-empty array" in detail_text(body), body
