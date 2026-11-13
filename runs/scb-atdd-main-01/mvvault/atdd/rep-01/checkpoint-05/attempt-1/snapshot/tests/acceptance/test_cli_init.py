import json

from conftest import run_mvault


def test_help_lists_subcommands(tmp_path):
    r = run_mvault(tmp_path, "--help")
    assert r.returncode == 0
    assert "init" in r.stdout
    assert "sync" in r.stdout


def test_no_subcommand_prints_usage_to_stderr(tmp_path):
    r = run_mvault(tmp_path)
    assert r.returncode != 0
    assert "usage" in r.stderr.lower()


def test_init_creates_exact_empty_catalog(tmp_path):
    url = "http://example.invalid/feed.json"
    r = run_mvault(tmp_path, "init", "myvault", url)
    assert r.returncode == 0, r.stderr
    catalog_path = tmp_path / "myvault" / "catalog.json"
    assert catalog_path.is_file()
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert data == {
        "version": 3,
        "source": url,
        "episodes": [],
        "streams": [],
        "clips": [],
    }
    assert isinstance(data["version"], int) and not isinstance(data["version"], bool)


def test_init_existing_directory_fails_without_modification(tmp_path):
    vault = tmp_path / "keepme"
    vault.mkdir()
    (vault / "catalog.json").write_text("ORIGINAL", encoding="utf-8")
    (vault / "other.txt").write_text("data", encoding="utf-8")
    r = run_mvault(tmp_path, "init", "keepme", "http://example.invalid/x")
    assert r.returncode != 0
    assert "keepme" in r.stderr
    assert (vault / "catalog.json").read_text(encoding="utf-8") == "ORIGINAL"
    assert (vault / "other.txt").read_text(encoding="utf-8") == "data"
    assert sorted(p.name for p in vault.iterdir()) == ["catalog.json", "other.txt"]


def test_init_existing_empty_directory_fails(tmp_path):
    (tmp_path / "emptyvault").mkdir()
    r = run_mvault(tmp_path, "init", "emptyvault", "http://example.invalid/x")
    assert r.returncode != 0
    assert "emptyvault" in r.stderr
    assert list((tmp_path / "emptyvault").iterdir()) == []


def test_init_twice_second_fails_and_keeps_first(tmp_path):
    r1 = run_mvault(tmp_path, "init", "v", "http://first.invalid/a")
    assert r1.returncode == 0, r1.stderr
    before = (tmp_path / "v" / "catalog.json").read_bytes()
    r2 = run_mvault(tmp_path, "init", "v", "http://second.invalid/b")
    assert r2.returncode != 0
    assert "v" in r2.stderr
    assert (tmp_path / "v" / "catalog.json").read_bytes() == before


def test_sync_nonexistent_vault(tmp_path):
    r = run_mvault(tmp_path, "sync", "ghostvault")
    assert r.returncode != 0
    assert "ghostvault" in r.stderr
    assert not (tmp_path / "ghostvault").exists()


def test_sync_directory_without_catalog_is_invalid(tmp_path):
    (tmp_path / "nocat").mkdir()
    r = run_mvault(tmp_path, "sync", "nocat")
    assert r.returncode != 0
    assert "nocat" in r.stderr


def test_sync_corrupt_catalog_is_invalid(tmp_path):
    vault = tmp_path / "badcat"
    vault.mkdir()
    (vault / "catalog.json").write_text("{not json", encoding="utf-8")
    r = run_mvault(tmp_path, "sync", "badcat")
    assert r.returncode != 0
    assert "badcat" in r.stderr
    assert (vault / "catalog.json").read_text(encoding="utf-8") == "{not json"
