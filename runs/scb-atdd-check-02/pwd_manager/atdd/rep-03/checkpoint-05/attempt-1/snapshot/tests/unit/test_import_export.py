import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pwd_manager as pm  # noqa: E402


def test_parse_args_defaults_and_negative_values():
    args = pm.parse_args(["-t", "-3", "-p", "0", "-a", "-1"])
    assert (args.clipboard_ttl, args.hide_delay, args.auto_lock) == (-3, 0, -1)
    assert args.format == "json"
    assert args.import_file is None and args.export_file is None


def test_load_import_file_normalizes_records(tmp_path):
    src = tmp_path / "in.json"
    src.write_text(json.dumps([{"name": "a", "category": None}]), encoding="utf-8")
    assert pm.load_import_file(src) == [
        {"name": "a", "url": "", "login": "", "password": "", "notes": "", "category": ""}]


@pytest.mark.parametrize("content", ['{"name": "a"}', '[1]', '[{"a": ', ''])
def test_load_import_file_rejects_bad_content(tmp_path, content):
    src = tmp_path / "in.json"
    src.write_text(content, encoding="utf-8")
    with pytest.raises(pm.ImportError_):
        pm.load_import_file(src)


def test_load_import_file_missing_mentions_path(tmp_path):
    src = tmp_path / "missing.json"
    with pytest.raises(pm.ImportError_, match="missing.json"):
        pm.load_import_file(src)


def test_import_records_reuses_and_creates_categories(tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "_payload_override", tmp_path / "v.dat")
    vault = pm.Vault(b"k" * 32, {"next_id": 1, "items": [], "next_cat_id": 1,
                                 "categories": [{"id": 1, "name": "Work"}]})
    vault.data["next_cat_id"] = 2
    rec = dict(url="", login="", password="", notes="")
    pm.import_records(vault, [dict(rec, name="x", category="Work"),
                              dict(rec, name="y", category="New"),
                              dict(rec, name="z", category="New"),
                              dict(rec, name="w", category="")])
    assert [c["name"] for c in vault.sorted_categories()] == ["Work", "New"]
    assert [r["category"] for r in pm.export_records(vault)] == ["Work", "New", "New", ""]
