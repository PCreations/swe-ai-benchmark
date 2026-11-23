"""Checkpoint 3: C++ (--cpp) and Rust (--rust) targets.

The generated native modules are compiled together with a small harness
(runner_cpp.cpp / runner_rs_main.rs) that drives the public API exactly as the
spec describes and prints rows as JSON. All language-generic scenarios from the
previous checkpoints (per-row transforms, prefix / window / state machine /
neighbor filtering, buffer independence, cache_dir resume) are re-run for the
native targets, plus checks specific to the new targets' public shapes.
Rust tests are skipped if cargo is not installed; C++ tests if no compiler is.
"""
import inspect
import os
import re
import subprocess
import sys

import pytest

import test_generation as tg
import test_more_transforms as tm
import test_qa_round1 as tq1
import test_qa_round1_stateful as tq1s
import test_qa_round2_neighbor as tq2
import test_stateful as ts
from conftest import (CARGO, NATIVE_LANGS, PROGRAM, SAMPLES, TIMEOUT, assert_rows_equal,
                      generate, read_sample_output, run, run_all, write_csv, write_jsonl)

CPP = NATIVE_LANGS[0]
RUST = NATIVE_LANGS[1]


def _make_gen(tmp_path):
    out = tmp_path / "gen"
    out.mkdir(exist_ok=True)

    def _gen(sample, lang, module="dyna"):
        generate(module, sample, out, lang)
        return out
    return _gen


def _call(fn, tmp_path, lang, **extra):
    kwargs = {}
    for name in inspect.signature(fn).parameters:
        if name == "gen":
            kwargs[name] = _make_gen(tmp_path)
        elif name == "tmp_path":
            kwargs[name] = tmp_path
        elif name == "lang":
            kwargs[name] = lang
        else:
            kwargs[name] = extra[name]
    fn(**kwargs)


# ---------------------------------------------------------------- previous scenarios, native targets

REUSED = [
    tg.test_spec_example_on_rearranged_sample_rows,
    tg.test_csv_compound_filter_generalizes,
    tg.test_jsonl_column_transforms_generalize,
    tg.test_json_threshold_filter_and_uppercase_generalize,
    tg.test_tsv_rename_drop_and_category_filter_generalize,
    tg.test_custom_module_name,
    tg.test_large_file_small_buffer,
    tg.test_large_csv_filter_small_buffer,
    tg.test_resume_across_processes,
    tg.test_full_runs_with_empty_and_complete_cache_are_identical,
    tg.test_cache_is_namespaced_per_input_path,
    tg.test_no_cache_means_no_resume,
    tm.test_split_concat_prefix_linear_and_bool_filter,
    tm.test_csv_linear_transform_and_category_filter,
    tm.test_large_json_array_streams_and_resumes,
    tq1.test_filter_numeric_greater_than_csv,
    tq1.test_filter_numeric_greater_than_jsonl,
    tq1s.test_cumulative_count_row_number,
    tq1s.test_neighbor_filter_not_equal_previous,
    tq1s.test_neighbor_filter_equal_previous_not_next,
    tq2.test_neighbor_filter_not_equal_next_drops_last_row,
    tq2.test_neighbor_filter_equal_keeps_last_of_duplicate_run,
    ts.test_cumulative_sum_generalizes_and_resumes,
    ts.test_prefix_sum_with_offset_generalizes_and_resumes,
    ts.test_prefix_counts_generalize_and_resume,
    ts.test_sliding_average_generalizes_and_resumes,
    ts.test_window_sum_larger_than_buffer_with_per_row_transform,
    ts.test_segment_id_on_threshold_crossings,
    ts.test_mode_state_machine_on_markers,
    ts.test_drop_row_when_next_row_matches,
    ts.test_drop_consecutive_duplicates_keeps_first_of_run,
    ts.test_next_row_filter_last_row_and_tiny_files,
]


@pytest.mark.parametrize("lang", NATIVE_LANGS)
@pytest.mark.parametrize("scenario", REUSED, ids=[f"{f.__module__}.{f.__name__}" for f in REUSED])
def test_previous_scenario_on_native_target(tmp_path, lang, scenario):
    _call(scenario, tmp_path, lang)


@pytest.mark.parametrize("lang", NATIVE_LANGS)
@pytest.mark.parametrize("k", [1, 7, 333])
def test_native_resume_after_interruption(tmp_path, lang, k):
    _call(tg.test_resume_after_interruption, tmp_path, lang, k=k)


SAMPLES_ALL = [
    ("example_csv", "csv"), ("filter_csv", "csv"), ("transforms_jsonl", "jsonl"),
    ("filter_json", "json"), ("tsv_basic", "tsv"), ("linear_csv", "csv"), ("strings_jsonl", "jsonl"),
    ("st_cumsum_csv", "csv"), ("st_avg3_jsonl", "jsonl"), ("st_segment_tsv", "tsv"),
    ("st_mode_jsonl", "jsonl"), ("st_next_drop_json", "json"), ("st_dedupe_csv", "csv"),
    ("st_window_sum_csv", "csv"), ("st_count_jsonl", "jsonl"), ("st_balance_jsonl", "jsonl"),
]


@pytest.mark.parametrize("lang", NATIVE_LANGS)
@pytest.mark.parametrize("sample,ext", SAMPLES_ALL)
def test_native_sample_reproduces_output(tmp_path, lang, sample, ext):
    out = _make_gen(tmp_path)(sample, lang)
    path = str(SAMPLES / sample / f"input.{ext}")
    expected = read_sample_output(sample)
    for buf in (1, 2, 64):
        assert_rows_equal(run_all(lang, out, "dyna", path, buffer=buf), expected)


@pytest.mark.parametrize("lang", NATIVE_LANGS)
@pytest.mark.parametrize("sample,ext", [("st_avg3_jsonl", "jsonl"), ("st_next_drop_json", "json"),
                                        ("st_segment_tsv", "tsv"), ("strings_jsonl", "jsonl")])
def test_native_rows_identical_to_python_target(tmp_path, lang, sample, ext):
    """Same sample + same input -> identical rows (values and types) across targets."""
    py_out = tmp_path / "py"
    py_out.mkdir()
    generate("dyna", sample, py_out, "python")
    nat_out = _make_gen(tmp_path)(sample, lang)
    path = str(SAMPLES / sample / f"input.{ext}")
    py_rows = run_all("python", py_out, "dyna", path, buffer=3)
    nat_rows = run_all(lang, nat_out, "dyna", path, buffer=3)
    assert len(py_rows) == len(nat_rows)
    for p, n in zip(py_rows, nat_rows):
        assert set(p) == set(n)
        for key in p:
            if isinstance(p[key], float) or isinstance(n[key], float):
                assert not isinstance(n[key], (bool, str)) and n[key] == pytest.approx(p[key]), (key, p, n)
            else:
                assert n[key] == p[key] and type(n[key]) is type(p[key]), (key, p, n)


# ---------------------------------------------------------------- value typing

@pytest.mark.parametrize("lang", NATIVE_LANGS)
def test_native_value_kinds_from_jsonl(tmp_path, lang):
    """JSON null/bool/int/float/string cells are exposed with the matching Value kind."""
    sample = tmp_path / "sample"
    sample.mkdir()
    rows = [{"id": 1, "name": "Ann", "ok": True, "score": 1.5, "note": None},
            {"id": 2, "name": "Bo", "ok": False, "score": 2.25, "note": "x"},
            {"id": 3, "name": "Cy", "ok": True, "score": -0.5, "note": None}]
    write_jsonl(sample / "input.jsonl", rows)
    write_jsonl(sample / "output.jsonl", rows)
    out = _make_gen(tmp_path)(sample, lang)
    data = tmp_path / "data.jsonl"
    new = [{"id": 10, "name": "Zoë \"q\"", "ok": False, "score": 0.125, "note": None},
           {"id": -4, "name": "tab\there", "ok": True, "score": 3.75, "note": "n"}]
    write_jsonl(data, new)
    got = run_all(lang, out, "dyna", str(data), buffer=1)
    assert got == new
    for g, e in zip(got, new):
        for k in e:
            assert type(g[k]) is type(e[k]), (k, g, e)


# ---------------------------------------------------------------- open() resets

@pytest.mark.parametrize("lang", NATIVE_LANGS)
def test_native_open_resets_stream_and_state_without_cache(tmp_path, lang):
    """Re-opening on the same instance restarts from the first row with fresh state."""
    out = _make_gen(tmp_path)("st_cumsum_csv", lang)
    vals = [(i * 5) % 9 + 1 for i in range(40)]
    data = tmp_path / "data.csv"
    write_csv(data, ["t", "value"], [[i + 1, v] for i, v in enumerate(vals)])
    expected, s = [], 0
    for i, v in enumerate(vals):
        s += v
        expected.append({"t": str(i + 1), "value": str(v), "cumulative": str(s)})
    parts = run(lang, out, "dyna", [(str(data), 6), (str(data), 3), (str(data), -1)],
                buffer=2, reuse=True)
    assert_rows_equal(parts[0], expected[:6])
    assert_rows_equal(parts[1], expected[:3])
    assert_rows_equal(parts[2], expected)


@pytest.mark.parametrize("lang", NATIVE_LANGS)
def test_native_open_other_file_on_same_instance(tmp_path, lang):
    out = _make_gen(tmp_path)("st_cumsum_csv", lang)
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    write_csv(a, ["t", "value"], [[1, 5], [2, 6], [3, 7]])
    write_csv(b, ["t", "value"], [[1, 100], [2, 1]])
    parts = run(lang, out, "dyna", [(str(a), 2), (str(b), -1)], buffer=4, reuse=True)
    assert_rows_equal(parts[0], [{"t": "1", "value": "5", "cumulative": "5"},
                                 {"t": "2", "value": "6", "cumulative": "11"}])
    assert_rows_equal(parts[1], [{"t": "1", "value": "100", "cumulative": "100"},
                                 {"t": "2", "value": "1", "cumulative": "101"}])


# ---------------------------------------------------------------- generated file shapes

def test_cpp_generates_header_and_source_with_module_namespace(tmp_path):
    out = tmp_path / "gen"
    out.mkdir()
    generate("dynacpp", "st_cumsum_csv", out, "cpp")
    header = (out / "dynacpp" / "dynamic_preprocessor.h").read_text(encoding="utf-8")
    assert (out / "dynacpp" / "dynamic_preprocessor.cpp").is_file()
    assert re.search(r"\bnamespace\s+dynacpp\b", header)
    assert "#pragma once" in header
    assert re.search(r"enum\s+class\s+ValueType", header)
    assert re.search(r"struct\s+Value\b", header)
    assert re.search(r"class\s+DynamicPreprocessor\b", header)
    # nothing written for other targets
    assert not (out / "dynacpp.js").exists()
    assert not (out / "dynacpp" / "__init__.py").exists()


def test_rust_generates_library_crate_named_after_module(tmp_path):
    out = tmp_path / "gen"
    out.mkdir()
    generate("dynars", "st_avg3_jsonl", out, "rust")
    toml = (out / "dynars" / "Cargo.toml").read_text(encoding="utf-8")
    lib = (out / "dynars" / "src" / "lib.rs").read_text(encoding="utf-8")
    m = re.search(r"^\[package\][^\[]*?^name\s*=\s*\"([^\"]+)\"", toml, re.M | re.S)
    assert m and m.group(1) == "dynars", toml
    lib_sec = re.search(r"^\[lib\]([^\[]*)", toml, re.M)
    if lib_sec:
        n = re.search(r"^name\s*=\s*\"([^\"]+)\"", lib_sec.group(1), re.M)
        assert n is None or n.group(1) == "dynars", toml
    # no external dependencies (the build must work offline)
    deps = re.search(r"^\[dependencies\]([^\[]*)", toml, re.M)
    assert deps is None or not re.search(r"^\s*[A-Za-z0-9_-]+\s*=", deps.group(1), re.M), toml
    assert re.search(r"pub\s+mod\s+api\b", lib) or (out / "dynars" / "src" / "api.rs").is_file()
    assert not (out / "dynars" / "__init__.py").exists()


@pytest.mark.skipif(CARGO is None, reason="cargo not available")
def test_rust_crate_builds_standalone_offline(tmp_path):
    out = tmp_path / "gen"
    out.mkdir()
    generate("dynars", "st_next_drop_json", out, "rust")
    env = dict(os.environ, CARGO_TARGET_DIR=str(tmp_path / "target"))
    proc = subprocess.run([CARGO, "build", "--offline", "-q"], cwd=str(out / "dynars"),
                          capture_output=True, text=True, timeout=55, env=env)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("lang", ["cpp", "rust"])
@pytest.mark.parametrize("sample", ["st_avg3_jsonl", "st_segment_tsv", "st_next_drop_json", "filter_csv"])
def test_native_generator_output_is_byte_identical(tmp_path, lang, sample):
    outs = []
    for i in range(2):
        out = tmp_path / f"gen{i}"
        out.mkdir()
        generate("dyna", sample, out, lang)
        files = {}
        for root, _, names in os.walk(out):
            for n in names:
                p = os.path.join(root, n)
                with open(p, "rb") as f:
                    files[os.path.relpath(p, out)] = f.read()
        assert files
        outs.append(files)
    assert outs[0] == outs[1]


# ---------------------------------------------------------------- CLI flags

def _cli(tmp_path, *flags):
    out = tmp_path / "gen"
    out.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, str(PROGRAM), "dyna", "--output", str(out),
         "--sample", str(SAMPLES / "example_csv"), *flags],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(tmp_path))


@pytest.mark.parametrize("flags", [
    (), ("--cpp", "--rust"), ("--python", "--cpp"), ("--javascript", "--rust"),
])
def test_exactly_one_target_flag_required(tmp_path, flags):
    proc = _cli(tmp_path, *flags)
    assert proc.returncode != 0
    assert not (tmp_path / "gen" / "dyna").exists() or not any((tmp_path / "gen" / "dyna").iterdir())


@pytest.mark.parametrize("flag", ["--cpp", "--rust"])
def test_new_target_flags_accepted(tmp_path, flag):
    proc = _cli(tmp_path, flag)
    assert proc.returncode == 0, proc.stderr
