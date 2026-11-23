"""QA round 1: scalar POCKET without AS must use the full `POCKET(<query>)` text as key."""
import json

from conftest import assert_ok, run_logql


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def test_pocket_in_select_without_as_correlated_key_includes_pocket(tmp_path):
    a = _write(tmp_path / "a.ndjson", [{"id": 1, "req": "r1"}])
    b = _write(tmp_path / "b.ndjson", [{"req": "r1", "status": 200}, {"req": "r2", "status": 500}])
    res = run_logql(
        "--source", f"a={a}", "--source", f"b={b}",
        "--query",
        "SELECT a.id, POCKET(SELECT b.status FROM b WHERE b.req = UPTREE.a.req) FROM a",
    )
    assert assert_ok(res) == [
        {"a.id": 1, "POCKET(SELECT b.status FROM b WHERE b.req = UPTREE.a.req)": 200}
    ]


def test_pocket_in_select_without_as_uncorrelated_key_includes_pocket(tmp_path):
    a = _write(tmp_path / "a.ndjson", [{"id": 1}, {"id": 2}])
    c = _write(tmp_path / "c.ndjson", [{"x": 1}, {"x": 2}, {"x": 3}])
    res = run_logql(
        "--source", f"a={a}", "--source", f"c={c}",
        "--query", "SELECT a.id, POCKET(SELECT COUNT(*) FROM c) FROM a",
    )
    key = "POCKET(SELECT COUNT(*) FROM c)"
    assert assert_ok(res) == [{"a.id": 1, key: 3}, {"a.id": 2, key: 3}]
