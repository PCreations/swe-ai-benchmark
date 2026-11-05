import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pwd_manager as pm  # noqa: E402


class MemVault(pm.Vault):
    def save(self):
        self.saved = getattr(self, "saved", 0) + 1


def test_import_reuses_and_creates_categories_with_single_save():
    v = MemVault(None, {"categories": [{"id": 1, "name": "Work"}],
                        "next_cat_id": 2})
    recs = [{"name": "a", "category": "Work"}, {"name": "b", "category": "N"},
            {"name": "c", "category": "N"}, {"name": "d", "category": ""}]
    assert v.import_records(recs) == 4
    assert v.saved == 1
    assert [c["name"] for c in v.sorted_categories()] == ["Work", "N"]
    assert [i["category"] for i in v.sorted_items()] == [1, 2, 2, None]
    out = v.export_records()
    assert [r["category"] for r in out] == ["Work", "N", "N", ""]
    assert out[0]["password"] == "" and out[0]["url"] == ""


def test_load_import_file_rejects_bad_input(tmp_path, capsys):
    missing = tmp_path / "missing.json"
    assert pm.load_import_file(str(missing)) is None
    assert str(missing) in capsys.readouterr().out
    bad = tmp_path / "bad.json"
    bad.write_text("[1,", encoding="utf-8")
    assert pm.load_import_file(str(bad)) is None
    mixed = tmp_path / "mixed.json"
    mixed.write_text(json.dumps([{"name": "x"}, 3]), encoding="utf-8")
    assert pm.load_import_file(str(mixed)) is None
    good = tmp_path / "good.json"
    good.write_text(json.dumps([{"name": "x"}]), encoding="utf-8")
    assert pm.load_import_file(str(good)) == [{"name": "x"}]


def test_negative_ttl_flags_parse():
    args = pm.parse_args(["-t", "-3", "-a", "-60", "-p", "0"])
    assert (args.clipboard_ttl, args.auto_lock, args.password_delay) == (-3, -60, 0)
    assert args.format == "json"
