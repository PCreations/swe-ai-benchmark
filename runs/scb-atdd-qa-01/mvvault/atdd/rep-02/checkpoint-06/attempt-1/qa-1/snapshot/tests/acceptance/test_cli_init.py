import json

from conftest import load_catalog


def test_help_lists_subcommands(mv):
    r = mv("--help")
    assert r.returncode == 0, r.stderr
    assert "init" in r.stdout
    assert "sync" in r.stdout


def test_no_subcommand_prints_usage_to_stderr(mv):
    r = mv()
    assert r.returncode != 0
    assert "usage" in r.stderr.lower()


def test_init_creates_vault_with_exact_catalog(mv, tmp_path):
    url = "http://example.invalid/feed.json"
    r = mv("init", "myvault", url)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "myvault").is_dir()
    catalog = load_catalog(tmp_path / "myvault" / "catalog.json")
    assert catalog == {
        "version": 3,
        "source": url,
        "episodes": [],
        "streams": [],
        "clips": [],
    }
    assert isinstance(catalog["version"], int)


def test_init_existing_directory_fails_without_modification(mv, tmp_path):
    vault = tmp_path / "existing"
    vault.mkdir()
    original = b'{"keep": "me"}'
    (vault / "catalog.json").write_bytes(original)
    (vault / "other.txt").write_bytes(b"data")

    r = mv("init", "existing", "http://example.invalid/x")
    assert r.returncode != 0
    assert "existing" in r.stderr
    assert (vault / "catalog.json").read_bytes() == original
    assert (vault / "other.txt").read_bytes() == b"data"
    assert sorted(p.name for p in vault.iterdir()) == ["catalog.json", "other.txt"]


def test_init_existing_empty_directory_fails(mv, tmp_path):
    (tmp_path / "emptyvault").mkdir()
    r = mv("init", "emptyvault", "http://example.invalid/x")
    assert r.returncode != 0
    assert "emptyvault" in r.stderr
    assert list((tmp_path / "emptyvault").iterdir()) == []


def test_init_second_time_fails_and_keeps_catalog(mv, tmp_path):
    assert mv("init", "v1", "http://example.invalid/a").returncode == 0
    before = (tmp_path / "v1" / "catalog.json").read_bytes()
    r = mv("init", "v1", "http://example.invalid/b")
    assert r.returncode != 0
    assert "v1" in r.stderr
    assert (tmp_path / "v1" / "catalog.json").read_bytes() == before
    assert json.loads(before)["source"] == "http://example.invalid/a"
