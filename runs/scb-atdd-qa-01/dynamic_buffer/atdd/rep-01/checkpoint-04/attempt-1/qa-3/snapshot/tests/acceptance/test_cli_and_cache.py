"""Generator CLI layout/determinism, streaming, caching and resuming."""

from pathlib import Path

import pytest

from conftest import assert_rows, generate, make_sample, run_module, write_file

EXT_PARAMS = ["csv", "tsv", "jsonl", "json"]


def _sample_rows():
    inp = [{"id": i, "name": f"n{i}", "score": s, "extra": f"x{i}"}
           for i, s in enumerate([10, 80, 30, 95, 60, 5, 75, 40], start=1)]
    out = [{"id": r["id"], "name": r["name"], "score": r["score"]} for r in inp if r["score"] >= 60]
    return inp, out


def _big_rows(n):
    # deterministic pseudo-random scores far from the threshold region (40..60)
    rows = []
    for i in range(1, n + 1):
        s = (i * 37) % 100
        if 40 <= s < 60:
            s = s - 30 if s < 50 else s + 30
        rows.append({"id": i, "name": f"n{i}", "score": s, "extra": f"x{i}"})
    return rows


def _expected(rows, ext):
    out = [{"id": r["id"], "name": r["name"], "score": r["score"]} for r in rows if r["score"] >= 60]
    if ext in ("csv", "tsv"):
        out = [{k: str(v) for k, v in r.items()} for r in out]
    return out


def _gen(tmp_path, lang, ext, module="dyna", sub="gen"):
    inp, out = _sample_rows()
    sample = make_sample(tmp_path / f"s_{sub}", ext, inp, out)
    return generate(module, sample, tmp_path / sub, lang), sample


# ------------------------------------------------------------------ layout

def test_python_package_layout(tmp_path):
    out, _ = _gen(tmp_path, "python", "csv", module="my_mod")
    assert (out / "my_mod" / "__init__.py").is_file()


def test_javascript_module_layout(tmp_path):
    out, _ = _gen(tmp_path, "javascript", "csv", module="my_mod")
    assert (out / "my_mod.js").is_file() or (out / "my_mod").is_dir()


def test_custom_module_name_is_importable(tmp_path, lang):
    out, sample = _gen(tmp_path, lang, "jsonl", module="pre_proc2")
    inp, expected = _sample_rows()
    rows = run_module(lang, out, "pre_proc2", sample / "input.jsonl", buffer=3, work=tmp_path)
    assert_rows(rows, expected)


@pytest.mark.parametrize("lang_name", ["python", "javascript"])
def test_generator_output_is_byte_identical(tmp_path, lang_name):
    inp, out = _sample_rows()
    sample = make_sample(tmp_path, "csv", inp, out)
    a = generate("dyna", sample, tmp_path / "a", lang_name)
    b = generate("dyna", sample, tmp_path / "b", lang_name)

    def files(root):
        return {str(p.relative_to(root)): p.read_bytes()
                for p in sorted(Path(root).rglob("*"))
                if p.is_file() and "__pycache__" not in p.parts}

    fa, fb = files(a), files(b)
    assert fa, "generator wrote no files"
    assert fa == fb


# ------------------------------------------------------------------ streaming

@pytest.mark.parametrize("ext", EXT_PARAMS)
def test_large_file_small_buffer(tmp_path, lang, ext):
    out, _ = _gen(tmp_path, lang, ext)
    rows = _big_rows(3000)
    data = write_file(tmp_path / f"big.{ext}", ext, rows)
    result = run_module(lang, out, "dyna", data, buffer=7, work=tmp_path)
    assert_rows(result, _expected(rows, ext))


@pytest.mark.parametrize("buffer", [1, 3, 1024])
def test_buffer_size_does_not_change_result(tmp_path, lang, buffer):
    out, _ = _gen(tmp_path, lang, "jsonl")
    rows = _big_rows(250)
    data = write_file(tmp_path / "data.jsonl", "jsonl", rows)
    result = run_module(lang, out, "dyna", data, buffer=buffer, work=tmp_path)
    assert_rows(result, _expected(rows, "jsonl"))


# ------------------------------------------------------------------ caching

def test_cache_dir_is_used(tmp_path, lang):
    out, _ = _gen(tmp_path, lang, "csv")
    rows = _big_rows(100)
    data = write_file(tmp_path / "data.csv", "csv", rows)
    cache = tmp_path / "cache"
    result = run_module(lang, out, "dyna", data, buffer=4, cache_dir=cache, work=tmp_path)
    assert_rows(result, _expected(rows, "csv"))
    assert cache.is_dir()
    assert any(p.is_file() for p in cache.rglob("*")), "no files written to cache_dir"


@pytest.mark.parametrize("ext", EXT_PARAMS)
@pytest.mark.parametrize("k", [1, 5, 37])
def test_resume_after_interruption(tmp_path, lang, ext, k):
    out, _ = _gen(tmp_path, lang, ext)
    rows = _big_rows(200)
    data = write_file(tmp_path / f"data.{ext}", ext, rows)
    full = run_module(lang, out, "dyna", data, buffer=4, work=tmp_path)
    assert_rows(full, _expected(rows, ext))

    cache = tmp_path / "cache"
    first = run_module(lang, out, "dyna", data, buffer=4, cache_dir=cache, limit=k, work=tmp_path)
    assert len(first) == k
    rest = run_module(lang, out, "dyna", data, buffer=4, cache_dir=cache, work=tmp_path)
    assert_rows(first + rest, full)


def test_multiple_interruptions(tmp_path, lang):
    out, _ = _gen(tmp_path, lang, "jsonl")
    rows = _big_rows(300)
    data = write_file(tmp_path / "data.jsonl", "jsonl", rows)
    full = run_module(lang, out, "dyna", data, buffer=5, work=tmp_path)
    cache = tmp_path / "cache"
    collected = []
    for k in (3, 10, 1, 22):
        part = run_module(lang, out, "dyna", data, buffer=5, cache_dir=cache, limit=k, work=tmp_path)
        assert len(part) == k
        collected += part
    collected += run_module(lang, out, "dyna", data, buffer=5, cache_dir=cache, work=tmp_path)
    assert_rows(collected, full)


def test_full_runs_with_empty_and_complete_cache_are_identical(tmp_path, lang):
    out, _ = _gen(tmp_path, lang, "csv")
    rows = _big_rows(150)
    data = write_file(tmp_path / "data.csv", "csv", rows)
    expected = _expected(rows, "csv")
    nocache = run_module(lang, out, "dyna", data, buffer=6, work=tmp_path)
    assert_rows(nocache, expected)
    cache = tmp_path / "cache"
    first = run_module(lang, out, "dyna", data, buffer=6, cache_dir=cache, work=tmp_path)
    assert_rows(first, expected)
    second = run_module(lang, out, "dyna", data, buffer=6, cache_dir=cache, work=tmp_path)
    assert_rows(second, expected)
    assert_rows(run_module(lang, out, "dyna", data, buffer=6, work=tmp_path), expected)


def test_cache_namespaced_per_input_path(tmp_path, lang):
    out, _ = _gen(tmp_path, lang, "jsonl")
    rows_a = _big_rows(120)
    rows_b = [dict(r, id=r["id"] + 10000, name="b" + r["name"]) for r in _big_rows(90)]
    a = write_file(tmp_path / "a.jsonl", "jsonl", rows_a)
    b = write_file(tmp_path / "b.jsonl", "jsonl", rows_b)
    full_a = run_module(lang, out, "dyna", a, buffer=4, work=tmp_path)
    full_b = run_module(lang, out, "dyna", b, buffer=4, work=tmp_path)
    assert_rows(full_a, _expected(rows_a, "jsonl"))
    assert_rows(full_b, _expected(rows_b, "jsonl"))

    cache = tmp_path / "cache"
    part_a = run_module(lang, out, "dyna", a, buffer=4, cache_dir=cache, limit=7, work=tmp_path)
    part_b = run_module(lang, out, "dyna", b, buffer=4, cache_dir=cache, limit=3, work=tmp_path)
    rest_a = run_module(lang, out, "dyna", a, buffer=4, cache_dir=cache, work=tmp_path)
    rest_b = run_module(lang, out, "dyna", b, buffer=4, cache_dir=cache, work=tmp_path)
    assert_rows(part_a + rest_a, full_a)
    assert_rows(part_b + rest_b, full_b)
