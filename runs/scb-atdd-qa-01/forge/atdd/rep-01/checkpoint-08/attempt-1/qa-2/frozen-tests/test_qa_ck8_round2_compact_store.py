"""QA round 2 (access-control checkpoint): "revision preserves compact json".

Earlier rounds only looked at stdout, which is already single-line compact JSON
(with key order and characters preserved). QA still rejects the scenario. The one
JSON the program writes that is *not* compact is the persistent data store:
``save()`` uses ``json.dump`` with its default ``", "`` / ``": "`` separators. A
compact store file (for example one seeded by the client) is rewritten in spaced
form by any revisioned write, so the revision-aware commands do not preserve
compact JSON on disk.

These tests run write commands at each revision and require every store file
the program writes to stay compact JSON: no spaced separators, and
byte-identical to a compact re-serialization of its own content (key order kept).
"""
import json
import subprocess
import sys

import pytest

from conftest import FORGE, Result

REVISIONS = ["1.0", "1.1", "1.2", "latest"]
STORES = ("blueprints.json", "allocations.json", "units.json", "modules.json", "tags.json")


@pytest.fixture
def env(tmp_path):
    data_dir = tmp_path / "data"

    def run(*args, stdin=None):
        if stdin is not None and not isinstance(stdin, str):
            stdin = json.dumps(stdin, separators=(",", ":"))
        proc = subprocess.run(
            [sys.executable, str(FORGE), "--data-dir", str(data_dir), *args],
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(tmp_path),
        )
        return Result(proc)

    return run, data_dir


def ok(res):
    assert res.code == 0, res
    return res.raw


def assert_store_compact(path):
    text = path.read_text(encoding="utf-8").rstrip("\n")
    content = json.loads(text)
    for spaced in (", ", ": ", "\n", "\t"):
        assert spaced not in text, f"{path.name} is not compact ({spaced!r}): {text!r}"
    assert text == json.dumps(content, separators=(",", ":"), ensure_ascii=False) or \
        text == json.dumps(content, separators=(",", ":")), f"{path.name}: {text!r}"


BP = {"name": "alpha", "requirement_sets": [{"resource_type": "gpu", "resource_count": 1}]}


@pytest.mark.parametrize("rev", REVISIONS)
def test_blueprint_store_stays_compact(env, rev):
    cli, data_dir = env
    ok(cli("--revision", rev, "blueprint", "create", stdin=BP))
    ok(cli("--revision", rev, "blueprint", "create", stdin={**BP, "name": "beta"}))
    assert_store_compact(data_dir / "blueprints.json")


@pytest.mark.parametrize("rev", REVISIONS)
def test_seeded_compact_store_preserved_after_revisioned_write(env, rev):
    cli, data_dir = env
    data_dir.mkdir()
    seeded = ('[{"uuid":"11111111-2222-4333-8444-555555555555","name":"seed",'
              '"requirement_sets":[{"resource_type":"cpu","resource_count":2}],'
              '"created_at":"2026-01-01T00:00:00Z"}]')
    (data_dir / "blueprints.json").write_text(seeded, encoding="utf-8")
    listed = ok(cli("--revision", rev, "blueprint", "list"))
    assert [b["name"] for b in listed["blueprints"]] == ["seed"]
    ok(cli("--revision", rev, "blueprint", "create", stdin=BP))
    path = data_dir / "blueprints.json"
    assert_store_compact(path)
    assert path.read_text(encoding="utf-8").startswith(seeded[:-1] + ","), path.read_text()


@pytest.mark.parametrize("rev", ["1.0", "1.2"])
def test_all_stores_stay_compact(env, rev):
    cli, data_dir = env
    ok(cli("--revision", rev, "blueprint", "create", stdin=BP))
    ok(cli("--revision", rev, "allocation", "create", stdin={"blueprint_name": "alpha"}))
    unit = ok(cli("--revision", rev, "unit", "create",
                  stdin={"category": "gpu", "manufacturer": "acme", "host": "h1", "capacity": 4}))
    module = ok(cli("--revision", rev, "module", "create",
                    stdin={"unit_uuid": unit["uuid"], "component_type": "pcie"}))
    ok(cli("--revision", rev, "tag", "create",
           stdin={"module_uuid": module["uuid"], "key": "env", "value": "prod"}))
    written = [name for name in STORES if (data_dir / name).exists()]
    assert written, sorted(p.name for p in data_dir.iterdir())
    for name in written:
        assert_store_compact(data_dir / name)
