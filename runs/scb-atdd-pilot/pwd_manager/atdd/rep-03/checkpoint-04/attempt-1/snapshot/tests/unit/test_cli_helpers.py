import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pwd_manager as pm  # noqa: E402


def test_parse_args_defaults_and_negative_values():
    args = pm.parse_args([])
    assert args.format == "json" and args.import_file is None
    args = pm.parse_args(["-t", "-4", "-p", "0", "-a", "-10"])
    assert (args.clipboard_ttl, args.hide_delay, args.auto_lock) == (-4, 0, -10)


def test_load_import_file_normalises_missing_fields(tmp_path):
    src = tmp_path / "in.json"
    src.write_text(json.dumps([{"name": "A", "category": None}]), encoding="utf-8")
    recs = pm.load_import_file(src)
    assert recs == [{"name": "A", "url": "", "login": "", "password": "",
                     "notes": "", "category": ""}]


def test_load_import_file_rejects_non_array_and_non_objects(tmp_path, capsys):
    src = tmp_path / "in.json"
    src.write_text(json.dumps({"name": "A"}), encoding="utf-8")
    assert pm.load_import_file(src) is None
    src.write_text(json.dumps([{"name": "A"}, 1]), encoding="utf-8")
    assert pm.load_import_file(src) is None
    assert pm.load_import_file(tmp_path / "missing.json") is None
    assert str(tmp_path / "missing.json") in capsys.readouterr().out


def test_import_records_reuses_and_creates_categories():
    saved = []
    vault = pm.Vault(None, {"categories": [{"id": 1, "name": "Work"}], "next_cat_id": 2})
    vault.save = lambda: saved.append(True)
    recs = [dict(name=n, url="", login="", password="", notes="", category=c)
            for n, c in (("a", "Work"), ("b", "New"), ("c", "New"), ("d", ""))]
    assert vault.import_records(recs) == 4
    assert [c["name"] for c in vault.categories] == ["Work", "New"]
    assert [e["category"] for e in vault.export_records()] == ["Work", "New", "New", ""]
    assert saved == [True]  # single atomic save
