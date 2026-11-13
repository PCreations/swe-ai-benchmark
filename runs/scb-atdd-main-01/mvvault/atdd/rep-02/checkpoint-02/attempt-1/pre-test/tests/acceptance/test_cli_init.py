import json

from conftest import run_cli, snapshot


def test_help_lists_subcommands(tmp_path):
    r = run_cli(["--help"], tmp_path)
    assert r.returncode == 0
    assert "init" in r.stdout
    assert "sync" in r.stdout


def test_no_subcommand_prints_usage_to_stderr(tmp_path):
    r = run_cli([], tmp_path)
    assert r.returncode != 0
    assert "usage" in r.stderr.lower()


def test_init_creates_exact_empty_catalog(tmp_path):
    url = "http://example.invalid/feed.json"
    r = run_cli(["init", "myvault", url], tmp_path)
    assert r.returncode == 0, r.stderr
    path = tmp_path / "myvault" / "catalog.json"
    assert path.is_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {
        "version": 3,
        "source": url,
        "episodes": [],
        "streams": [],
        "clips": [],
    }
    assert type(data["version"]) is int


def test_init_does_not_contact_source(tmp_path, source):
    r = run_cli(["init", "v", source.url], tmp_path)
    assert r.returncode == 0, r.stderr
    assert json.loads((tmp_path / "v" / "catalog.json").read_text())["source"] == source.url


def test_init_existing_vault_directory_fails_without_modification(tmp_path):
    r = run_cli(["init", "dupvault", "http://a.invalid/x"], tmp_path)
    assert r.returncode == 0, r.stderr
    before = snapshot(tmp_path / "dupvault")
    r = run_cli(["init", "dupvault", "http://b.invalid/y"], tmp_path)
    assert r.returncode != 0
    assert "dupvault" in r.stderr
    assert snapshot(tmp_path / "dupvault") == before


def test_init_existing_plain_directory_fails_and_keeps_contents(tmp_path):
    d = tmp_path / "olddir"
    d.mkdir()
    (d / "notes.txt").write_bytes(b"keep me")
    r = run_cli(["init", "olddir", "http://a.invalid/x"], tmp_path)
    assert r.returncode != 0
    assert "olddir" in r.stderr
    assert snapshot(d) == {"notes.txt": b"keep me"}
