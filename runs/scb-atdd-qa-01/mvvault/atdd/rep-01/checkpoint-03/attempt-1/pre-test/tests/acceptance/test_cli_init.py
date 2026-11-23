import json

from conftest import run_mvault


def test_help_prints_usage_with_subcommands(workdir):
    r = run_mvault("--help", cwd=workdir)
    assert r.returncode == 0
    out = r.stdout.lower()
    assert "usage" in out
    assert "init" in out
    assert "sync" in out


def test_no_subcommand_prints_usage_to_stderr(workdir):
    r = run_mvault(cwd=workdir)
    assert r.returncode != 0
    assert "usage" in r.stderr.lower()


def test_init_creates_vault_with_exact_empty_catalog(workdir):
    url = "http://example.invalid/media/feed.json"
    r = run_mvault("init", "myvault", url, cwd=workdir)
    assert r.returncode == 0, r.stderr
    catalog_path = workdir / "myvault" / "catalog.json"
    assert catalog_path.is_file()
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert data == {
        "version": 3,
        "source": url,
        "episodes": [],
        "streams": [],
        "clips": [],
    }
    assert type(data["version"]) is int


def test_init_does_not_contact_source(workdir, source):
    r = run_mvault("init", "v", source.url, cwd=workdir)
    assert r.returncode == 0, r.stderr
    assert source.requests == []


def test_init_existing_directory_fails_without_modification(workdir):
    vault = workdir / "taken"
    vault.mkdir()
    (vault / "catalog.json").write_bytes(b'{"keep": "me"}')
    (vault / "other.txt").write_bytes(b"untouched")
    r = run_mvault("init", "taken", "http://example.invalid/x", cwd=workdir)
    assert r.returncode != 0
    assert "taken" in r.stderr
    assert (vault / "catalog.json").read_bytes() == b'{"keep": "me"}'
    assert (vault / "other.txt").read_bytes() == b"untouched"
    assert sorted(p.name for p in vault.iterdir()) == ["catalog.json", "other.txt"]


def test_init_existing_empty_directory_fails(workdir):
    (workdir / "emptyvault").mkdir()
    r = run_mvault("init", "emptyvault", "http://example.invalid/x", cwd=workdir)
    assert r.returncode != 0
    assert "emptyvault" in r.stderr
    assert list((workdir / "emptyvault").iterdir()) == []
