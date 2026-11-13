"""Additional stateful tests: stateful columns combined with (neighbor) filters."""
import pytest


def _resume(gen, path, buffer, cuts, cache):
    parts = []
    for k in cuts:
        got = gen.run(path, buffer=buffer, cache_dir=cache, limit=k)
        assert len(got) == k
        parts += got
    return parts + gen.run(path, buffer=buffer, cache_dir=cache)


def _count_kept(rows):
    out = []
    for r in rows:
        if r["status"] == "skip":
            continue
        out.append({"id": r["id"], "status": r["status"], "n": len(out) + 1})
    return out


def test_filter_with_running_count(gen, tmp_path):
    st = ["ok", "skip", "ok", "warn", "skip", "skip", "ok", "warn", "ok", "skip"]
    inp = [{"id": i, "status": s} for i, s in enumerate(st)]
    gen.build("jsonl", inp, _count_kept(inp))
    cyc = ["skip", "ok", "warn", "ok", "skip", "skip", "ok"]
    new = [{"id": i, "status": cyc[(i * 3) % 7]} for i in range(120)]
    p = gen.data("d.jsonl", "jsonl", new)
    exp = _count_kept(new)
    for b in (1, 4, 500):
        assert gen.run(p, buffer=b) == exp
    assert _resume(gen, p, 2, (1, 5, 13), tmp_path / "c") == gen.run(p, buffer=2)


def _lookahead_cumsum(rows):
    out, tot = [], 0
    for i, r in enumerate(rows):
        tot += r["v"]
        if i + 1 < len(rows) and rows[i + 1]["kind"] == "retract":
            continue
        if r["kind"] == "retract":
            continue
        out.append({"kind": r["kind"], "v": r["v"], "tot": tot})
    return out


def test_lookahead_filter_with_cumulative_over_all_rows(gen, tmp_path):
    kinds = ["new", "new", "retract", "new", "upd", "new", "retract", "upd", "new", "new"]
    inp = [{"kind": k, "v": (i * 7) % 5 + 1} for i, k in enumerate(kinds)]
    gen.build("json", inp, _lookahead_cumsum(inp))
    pat = ["new", "upd", "retract", "new", "new", "upd", "retract", "new"]
    new = [{"kind": pat[(i * 5) % 8], "v": (i * 3) % 11} for i in range(130)]
    p = gen.data("d.json", "json", new)
    exp = _lookahead_cumsum(new)
    full = gen.run(p, buffer=1)
    assert full == exp
    assert gen.run(p, buffer=7) == full
    assert _resume(gen, p, 3, (1, 1, 6, 20), tmp_path / "c") == full
