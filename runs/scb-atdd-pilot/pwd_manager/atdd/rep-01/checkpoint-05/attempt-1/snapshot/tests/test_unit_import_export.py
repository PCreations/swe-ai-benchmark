"""Unit tests for import parsing, category mapping and argument parsing."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pwd_manager as pm  # noqa: E402


class MemVault(pm.Vault):
    def __init__(self):
        super().__init__(None, {"next_id": 1, "items": [], "next_category_id": 1,
                                "categories": []})
        self.saves = 0

    def save(self):
        self.saves += 1


def write(tmp_path, data):
    p = tmp_path / "in.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return p


def test_read_import_normalizes_missing_fields(tmp_path):
    recs = pm.read_import_file(write(tmp_path, [{"name": "A", "notes": None}]))
    assert recs == [{"name": "A", "url": "", "login": "", "password": "", "notes": "",
                     "category": ""}]


@pytest.mark.parametrize("data", ['{"a": 1}', "[1]", '[{"name": "x"}, "s"]', "[{"])
def test_read_import_rejects_bad_content(tmp_path, data):
    with pytest.raises(pm.ImportFileError):
        pm.read_import_file(write(tmp_path, data))


def test_read_import_missing_file_mentions_path(tmp_path):
    missing = tmp_path / "nope.json"
    with pytest.raises(pm.ImportFileError, match=str(missing)):
        pm.read_import_file(missing)


def test_import_records_maps_categories_and_saves_once():
    v = MemVault()
    v.add_category("Work", save=False)
    base = {"url": "", "login": "", "password": "", "notes": ""}
    v.import_records([dict(base, name="a", category="Work"),
                      dict(base, name="b", category="New"),
                      dict(base, name="c", category="New"),
                      dict(base, name="d", category="")])
    assert v.saves == 1
    assert [c["name"] for c in v.sorted_categories()] == ["Work", "New"]
    assert [r["category"] for r in v.export_records()] == ["Work", "New", "New", ""]


def test_import_records_skips_exact_duplicates():
    v = MemVault()
    v.add("a", "u", "l", "p", "n", save=False)
    rec = {"name": "a", "url": "u", "login": "l", "password": "p", "notes": "n",
           "category": ""}
    v.import_records([rec, dict(rec, password="other")])
    assert len(v.items) == 2


def test_parse_args_accepts_negative_values():
    args = pm.parse_args(["-t", "-7", "-p", "-1", "-a", "-3"])
    assert (args.clipboard_ttl, args.hide_delay, args.auto_lock) == (-7, -1, -3)
    assert args.format == "json"
