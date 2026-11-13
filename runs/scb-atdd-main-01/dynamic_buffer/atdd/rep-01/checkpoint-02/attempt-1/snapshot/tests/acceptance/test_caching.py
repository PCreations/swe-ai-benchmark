"""Acceptance tests: caching and resuming via cache_dir."""
import pytest

COLS = ["id", "name", "score"]


def _sample_rows():
    return [[str(i), f"n{i}", str(s)] for i, s in
            enumerate([10, 60, 45, 80, 51, 3, 99, 50, 70, 20])]


def _build(gen):
    inp = _sample_rows()
    out = [[r[0], r[1].upper(), r[2]] for r in inp if int(r[2]) > 50]
    gen.build("csv", inp, out, COLS, COLS)


def _data(gen, name, n, offset=0):
    rows = [[str(i + offset), f"p{i}", str((i * 37) % 101)] for i in range(n)]
    return gen.data(name, "csv", rows, COLS)


def _expected(n, offset=0):
    return [{"id": str(i + offset), "name": f"P{i}", "score": str((i * 37) % 101)}
            for i in range(n) if (i * 37) % 101 > 50]


def test_no_cache_full_run(gen):
    _build(gen)
    p = _data(gen, "d.csv", 300)
    assert gen.run(p, buffer=7) == _expected(300)


@pytest.mark.parametrize("k", [1, 5, 40])
def test_resume_after_interruption(gen, tmp_path, k):
    _build(gen)
    p = _data(gen, "d.csv", 300)
    cache = tmp_path / "cache"
    full = gen.run(p, buffer=8)
    first = gen.run(p, buffer=8, cache_dir=cache, limit=k)
    assert len(first) == k
    assert cache.is_dir() and any(cache.rglob("*")), "cache_dir not used"
    rest = gen.run(p, buffer=8, cache_dir=cache)
    assert first + rest == full
    assert full == _expected(300)


def test_multiple_interruptions(gen, tmp_path):
    _build(gen)
    p = _data(gen, "d.csv", 200)
    cache = tmp_path / "cache"
    full = gen.run(p, buffer=4)
    parts = []
    for k in (3, 7, 11):
        parts += gen.run(p, buffer=4, cache_dir=cache, limit=k)
    parts += gen.run(p, buffer=4, cache_dir=cache)
    assert parts == full


def test_complete_cache_rerun_same_rows(gen, tmp_path):
    _build(gen)
    p = _data(gen, "d.csv", 150)
    cache = tmp_path / "cache"
    expected = _expected(150)
    assert gen.run(p, buffer=5, cache_dir=cache) == expected
    # Full rerun with a complete cache yields the same sequence.
    assert gen.run(p, buffer=5, cache_dir=cache) == expected
    assert gen.run(p, buffer=5, cache_dir=cache) == expected


def test_empty_cache_dir_reruns_deterministic(gen, tmp_path):
    _build(gen)
    p = _data(gen, "d.csv", 120)
    a = gen.run(p, buffer=3, cache_dir=tmp_path / "c1")
    b = gen.run(p, buffer=3, cache_dir=tmp_path / "c2")
    c = gen.run(p, buffer=3)
    assert a == b == c == _expected(120)


def test_cache_namespaced_per_input_path(gen, tmp_path):
    _build(gen)
    p1 = _data(gen, "one.csv", 200)
    p2 = _data(gen, "two.csv", 200, offset=10000)
    cache = tmp_path / "cache"
    full1, full2 = _expected(200), _expected(200, offset=10000)

    a1 = gen.run(p1, buffer=6, cache_dir=cache, limit=10)
    b1 = gen.run(p2, buffer=6, cache_dir=cache, limit=4)
    b2 = gen.run(p2, buffer=6, cache_dir=cache)
    a2 = gen.run(p1, buffer=6, cache_dir=cache)
    assert a1 + a2 == full1
    assert b1 + b2 == full2


def test_resume_jsonl(gen, tmp_path):
    # ids are a permutation so the filter can only be inferred on "v"
    inp = [{"id": (i * 5) % 12, "v": i, "tag": "t"} for i in range(12)]
    out = [{"id": r["id"], "v": r["v"] * 2 + 1} for r in inp if r["v"] >= 9]
    gen.build("jsonl", inp, out)
    new = [{"id": i, "v": i, "tag": "z"} for i in range(400)]
    p = gen.data("d.jsonl", "jsonl", new)
    cache = tmp_path / "cache"
    full = gen.run(p, buffer=10)
    assert [r["id"] for r in full] == list(range(9, 400))
    assert [r["v"] for r in full] == pytest.approx([2 * i + 1 for i in range(9, 400)])
    first = gen.run(p, buffer=10, cache_dir=cache, limit=25)
    rest = gen.run(p, buffer=10, cache_dir=cache)
    assert first + rest == full
