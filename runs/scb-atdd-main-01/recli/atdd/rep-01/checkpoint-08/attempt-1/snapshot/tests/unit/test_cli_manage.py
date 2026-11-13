"""Unit tests for update lookup and var_export helpers."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import cli_manage  # noqa: E402


def _releases(tmp_path, monkeypatch, versions, extra=()):
    rel = [{"tag_name": f"v{v}", "assets": [{"name": "a.zip",
                                            "browser_download_url": f"https://x/{v}.zip"}]}
           for v in versions] + list(extra)
    p = tmp_path / "rel.json"
    p.write_text(json.dumps(rel))
    monkeypatch.setenv("APPCTL_RELEASES_URL", p.as_uri())


def test_find_updates_newest_per_type(tmp_path, monkeypatch):
    _releases(tmp_path, monkeypatch, ["0.1.1", "0.1.2", "0.2.0", "0.10.0", "2.0.0", "1.0.0"])
    got = [(u["version"], u["update_type"]) for u in cli_manage.find_updates("0.1.0")]
    assert got == [("0.1.2", "patch"), ("0.10.0", "minor"), ("2.0.0", "major")]


def test_find_updates_ignores_drafts_and_prereleases(tmp_path, monkeypatch):
    _releases(tmp_path, monkeypatch, [], extra=[
        {"tag_name": "v9.0.0", "draft": True, "assets": []},
        {"tag_name": "v8.0.0", "prerelease": True, "assets": []}])
    assert cli_manage.find_updates("0.1.0") == []


def test_var_export_nested():
    text = cli_manage.var_export({"a": {"b": True, "c": None}, "d": "it's"})
    assert text.splitlines() == ["array (", "  'a' => ", "  array (", "    'b' => true,",
                                 "    'c' => NULL,", "  ),", "  'd' => 'it\\'s',", ")"]
