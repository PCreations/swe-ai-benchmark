"""Checkpoint 3: C++ (--cpp) and Rust (--rust) targets.

Only the public interface is used: the generator CLI, and the generated
C++ sources / Rust crate, which are compiled together with a small harness
(written by these tests) that prints the produced rows as JSON.

The harness binary takes: <data_path> <buffer> <cache_dir|""> <limit> <reopen_k>
 * limit < 0  -> consume everything, otherwise stop after `limit` rows
 * reopen_k>0 -> first open the file and consume `reopen_k` rows, then call
                 open() again on the same object before the real run.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from conftest import GENERATOR, ROOT, assert_rows, generate, make_sample, run_module, write_file
from test_cli_and_cache import _big_rows, _expected, _sample_rows
from test_stateful import CASES, _rows, check

BUILD_TIMEOUT = 55
RUN_TIMEOUT = 30


def _cxx():
    for name in ("c++", "g++", "clang++"):
        p = shutil.which(name)
        if p:
            return p
    return None


def _need_cxx():
    cxx = _cxx()
    if cxx is None:
        pytest.skip("no C++ compiler available")
    return cxx


def _need_cargo():
    cargo = shutil.which("cargo")
    if cargo is None:
        pytest.skip("cargo is not available")
    return cargo


# ---------------------------------------------------------------- C++ harness

CPP_HARNESS = r"""
#include "dynamic_preprocessor.h"
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <string>
#include <iostream>

using namespace @MOD@;

static void put_str(std::string& o, const std::string& s) {
    o += '"';
    for (unsigned char c : s) {
        if (c == '"') o += "\\\"";
        else if (c == '\\') o += "\\\\";
        else if (c < 0x20) { char buf[8]; std::snprintf(buf, sizeof buf, "\\u%04x", c); o += buf; }
        else o += static_cast<char>(c);
    }
    o += '"';
}

static void put_val(std::string& o, const Value& v) {
    switch (v.type) {
        case ValueType::Null: o += "null"; break;
        case ValueType::Bool: o += v.bool_value ? "true" : "false"; break;
        case ValueType::Int: o += std::to_string(v.int_value); break;
        case ValueType::Double: {
            char buf[64];
            std::snprintf(buf, sizeof buf, "%.17g", v.double_value);
            std::string s(buf);
            if (s.find_first_of(".eEni") == std::string::npos) s += ".0";
            o += s;
            break;
        }
        case ValueType::String: put_str(o, v.string_value); break;
    }
}

int main(int argc, char** argv) {
    if (argc < 6) return 2;
    std::string path = argv[1];
    std::size_t buffer = static_cast<std::size_t>(std::strtoull(argv[2], nullptr, 10));
    std::string cache = argv[3];
    long limit = std::atol(argv[4]);
    long reopen = std::atol(argv[5]);

    std::unique_ptr<DynamicPreprocessor> pre;
    if (cache.empty()) pre.reset(new DynamicPreprocessor(buffer));
    else pre.reset(new DynamicPreprocessor(buffer, cache));

    Row row;
    if (reopen > 0) {
        pre->open(path);
        for (long i = 0; i < reopen && pre->next(row); ++i) {}
    }
    pre->open(path);

    std::string out = "[";
    long count = 0;
    while ((limit < 0 || count < limit) && pre->next(row)) {
        if (count > 0) out += ",";
        out += "{";
        bool first = true;
        for (const auto& kv : row) {
            if (!first) out += ",";
            first = false;
            put_str(out, kv.first);
            out += ":";
            put_val(out, kv.second);
        }
        out += "}";
        ++count;
    }
    out += "]";
    pre.reset();
    std::cout << out;
    std::cout.flush();
    return 0;
}
"""


# ---------------------------------------------------------------- Rust harness

RUST_HARNESS = r"""
use @MOD@::api::{DynamicPreprocessor, Row, Value};
use std::env;
use std::io::Write;

fn put_str(o: &mut String, s: &str) {
    o.push('"');
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o.push('"');
}

fn put_val(o: &mut String, v: &Value) {
    match v {
        Value::Null => o.push_str("null"),
        Value::Bool(b) => o.push_str(if *b { "true" } else { "false" }),
        Value::Int(i) => o.push_str(&i.to_string()),
        Value::Float(f) => o.push_str(&format!("{:?}", f)),
        Value::Str(s) => put_str(o, s),
    }
}

fn main() {
    let a: Vec<String> = env::args().collect();
    let path = a[1].clone();
    let buffer: usize = a[2].parse().unwrap();
    let cache = a[3].clone();
    let limit: i64 = a[4].parse().unwrap();
    let reopen: usize = a[5].parse().unwrap();

    let mut pre = DynamicPreprocessor::new(buffer, if cache.is_empty() { None } else { Some(cache.as_str()) });
    if reopen > 0 {
        pre.open(&path).unwrap();
        for _ in 0..reopen {
            if pre.next().is_none() {
                break;
            }
        }
    }
    pre.open(&path).unwrap();
    let rows: Vec<Row> = if limit < 0 {
        pre.by_ref().collect()
    } else {
        pre.by_ref().take(limit as usize).collect()
    };
    drop(pre);

    let mut out = String::from("[");
    for (i, row) in rows.iter().enumerate() {
        if i > 0 {
            out.push(',');
        }
        out.push('{');
        for (j, (k, v)) in row.iter().enumerate() {
            if j > 0 {
                out.push(',');
            }
            put_str(&mut out, k);
            out.push(':');
            put_val(&mut out, v);
        }
        out.push('}');
    }
    out.push(']');
    let stdout = std::io::stdout();
    let mut h = stdout.lock();
    h.write_all(out.as_bytes()).unwrap();
    h.flush().unwrap();
}
"""


def _rust_lib_name(cargo_toml):
    data = tomllib.loads(Path(cargo_toml).read_text(encoding="utf-8"))
    pkg = data.get("package", {}).get("name")
    lib = data.get("lib", {}).get("name") or (pkg or "").replace("-", "_")
    return pkg, lib


# ---------------------------------------------------------------- builders

class Native:
    """A compiled harness binary linked against a generated module."""

    def __init__(self, binary, work):
        self.binary = str(binary)
        self.work = Path(work)

    def run(self, data, buffer=1024, cache_dir=None, limit=-1, reopen=0):
        args = [self.binary, str(Path(data).resolve()), str(buffer),
                str(Path(cache_dir).resolve()) if cache_dir else "", str(limit), str(reopen)]
        proc = subprocess.run(args, capture_output=True, timeout=RUN_TIMEOUT, cwd=str(self.work))
        stdout = proc.stdout.decode("utf-8")
        assert proc.returncode == 0, f"harness failed ({proc.returncode}):\n{stdout}\n{proc.stderr.decode('utf-8', 'replace')}"
        return json.loads(stdout)


def build_cpp(out_dir, module, work):
    cxx = _need_cxx()
    mod_dir = Path(out_dir).resolve() / module
    work = Path(work).resolve()
    src = work / "cpp_harness.cpp"
    src.write_text(CPP_HARNESS.replace("@MOD@", module), encoding="utf-8")
    binary = work / "cpp_harness_bin"
    cmd = [cxx, "-std=c++17", "-O0", "-I", str(mod_dir), str(src),
           str(mod_dir / "dynamic_preprocessor.cpp"), "-o", str(binary)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=BUILD_TIMEOUT, cwd=str(work))
    assert proc.returncode == 0, f"C++ compilation failed:\n{proc.stdout}\n{proc.stderr}"
    return Native(binary, work)


def build_rust(out_dir, module, work):
    cargo = _need_cargo()
    crate = Path(out_dir).resolve() / module
    work = Path(work).resolve()
    pkg, lib = _rust_lib_name(crate / "Cargo.toml")
    assert lib == module
    h = work / "rust_harness"
    (h / "src").mkdir(parents=True, exist_ok=True)
    crate_path = str(crate).replace("\\", "/")
    (h / "Cargo.toml").write_text(
        "[package]\n"
        'name = "rust_harness"\n'
        'version = "0.1.0"\n'
        'edition = "2021"\n\n'
        "[workspace]\n\n"
        "[dependencies]\n"
        f'{module} = {{ package = "{pkg}", path = "{crate_path}" }}\n',
        encoding="utf-8")
    (h / "src" / "main.rs").write_text(RUST_HARNESS.replace("@MOD@", module), encoding="utf-8")
    target = work / "rust_target"
    env = dict(os.environ, CARGO_TARGET_DIR=str(target))
    proc = subprocess.run([cargo, "build", "--quiet"], capture_output=True, text=True,
                          timeout=BUILD_TIMEOUT, cwd=str(h), env=env)
    assert proc.returncode == 0, f"cargo build failed:\n{proc.stdout}\n{proc.stderr}"
    exe = target / "debug" / ("rust_harness.exe" if sys.platform == "win32" else "rust_harness")
    assert exe.is_file()
    return Native(exe, work)


BUILDERS = {"cpp": build_cpp, "rust": build_rust}


@pytest.fixture(params=["cpp", "rust"])
def native(request):
    if request.param == "cpp":
        _need_cxx()
    else:
        _need_cargo()
    return request.param


def _files(root):
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(Path(root).rglob("*"))
            if p.is_file() and "target" not in p.relative_to(root).parts
            and "__pycache__" not in p.parts and p.name != "Cargo.lock"}


# ---------------------------------------------------------------- CLI

def _simple_sample(tmp_path, ext="csv"):
    inp, out = _sample_rows()
    return make_sample(tmp_path / f"s_{ext}", ext, inp, out)


@pytest.mark.parametrize("flags", [[], ["--cpp", "--rust"], ["--python", "--cpp"],
                                   ["--javascript", "--rust"]])
def test_exactly_one_target_flag_required(tmp_path, flags):
    sample = _simple_sample(tmp_path)
    cmd = [sys.executable, str(GENERATOR), "dyna", "--output", str(tmp_path / "gen"),
           "--sample", str(sample)] + flags
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, cwd=str(ROOT))
    assert proc.returncode != 0


def test_cpp_layout_and_namespace(tmp_path):
    sample = _simple_sample(tmp_path)
    out = generate("dynacpp", sample, tmp_path / "gen", "cpp")
    d = out / "dynacpp"
    assert (d / "dynamic_preprocessor.h").is_file()
    assert (d / "dynamic_preprocessor.cpp").is_file()
    header = (d / "dynamic_preprocessor.h").read_text(encoding="utf-8")
    assert re.search(r"\bnamespace\s+dynacpp\b", header)
    assert "DynamicPreprocessor" in header


def test_rust_layout_and_crate_name(tmp_path):
    sample = _simple_sample(tmp_path, "jsonl")
    out = generate("dynars", sample, tmp_path / "gen", "rust")
    d = out / "dynars"
    assert (d / "Cargo.toml").is_file()
    assert (d / "src" / "lib.rs").is_file()
    _, lib = _rust_lib_name(d / "Cargo.toml")
    assert lib == "dynars"
    assert re.search(r"\bpub\s+mod\s+api\b", (d / "src" / "lib.rs").read_text(encoding="utf-8"))


@pytest.mark.parametrize("target", ["cpp", "rust"])
@pytest.mark.parametrize("name", ["cumsum_csv", "avg3_jsonl", "mode_events_csv", "drop_before_retry_jsonl"])
def test_native_generation_is_byte_identical(tmp_path, target, name):
    c = CASES[name]
    sample = make_sample(tmp_path / "s", c["ext"], c["sample_in"], _rows(c["ref"](c["sample_in"])))
    a = generate("dyna", sample, tmp_path / "a", target)
    b = generate("dyna", sample, tmp_path / "b", target)
    fa, fb = _files(a), _files(b)
    assert fa, "generator wrote no files"
    assert fa == fb


def test_other_targets_still_generated_after_native(tmp_path):
    """Generating C++/Rust does not affect the Python target into another dir."""
    sample = _simple_sample(tmp_path, "jsonl")
    generate("dyna", sample, tmp_path / "gen_cpp", "cpp")
    generate("dyna", sample, tmp_path / "gen_rs", "rust")
    out = generate("dyna", sample, tmp_path / "gen_py", "python")
    assert (out / "dyna" / "__init__.py").is_file()


def test_rust_crate_builds_in_place(tmp_path):
    cargo = _need_cargo()
    sample = _simple_sample(tmp_path, "jsonl")
    out = generate("dynars", sample, tmp_path / "gen", "rust")
    proc = subprocess.run([cargo, "build", "--quiet"], capture_output=True, text=True,
                          timeout=BUILD_TIMEOUT, cwd=str(out / "dynars"))
    assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------- per-row behaviour

@pytest.mark.parametrize("ext", ["csv", "tsv", "jsonl", "json"])
def test_native_per_row_filter_and_drop(tmp_path, native, ext):
    inp, out = _sample_rows()
    sample = make_sample(tmp_path / "s", ext, inp, out)
    gen = generate("dyna", sample, tmp_path / "gen", native)
    h = BUILDERS[native](gen, "dyna", tmp_path)
    expected_sample = [{k: (str(v) if ext in ("csv", "tsv") else v) for k, v in r.items()} for r in out]
    assert_rows(h.run(sample / f"input.{ext}", buffer=2), expected_sample)
    rows = _big_rows(1500)
    data = write_file(tmp_path / f"big.{ext}", ext, rows)
    for buffer in (1, 7, 1024):
        assert_rows(h.run(data, buffer=buffer), _expected(rows, ext))


def test_native_value_types_from_jsonl(tmp_path, native):
    """JSON scalars keep their types: int -> Int, float -> Double/Float,
    bool -> Bool, null -> Null, string -> String."""
    inp = [{"id": i, "price": p, "flag": f, "note": n, "junk": "zz"}
           for i, (p, f, n) in enumerate(zip([1.5, 2.25, 3.75, 0.5], [True, False, True, False],
                                              ["a", None, "c", None]), start=1)]
    out = [{k: v for k, v in r.items() if k != "junk"} for r in inp]
    sample = make_sample(tmp_path / "s", "jsonl", inp, out)
    gen = generate("dyna", sample, tmp_path / "gen", native)
    h = BUILDERS[native](gen, "dyna", tmp_path)
    new = [{"id": i, "price": i + 0.25, "flag": i % 2 == 0, "note": None if i % 3 == 0 else f"n{i}",
            "junk": "q"} for i in range(1, 60)]
    data = write_file(tmp_path / "data.jsonl", "jsonl", new)
    got = h.run(data, buffer=3)
    exp = [{k: v for k, v in r.items() if k != "junk"} for r in new]
    assert len(got) == len(exp)
    for g, e in zip(got, exp):
        assert set(g) == set(e)
        for k in e:
            assert type(g[k]) is type(e[k]) and g[k] == e[k], (k, g[k], e[k])


def test_native_rows_match_python_target(tmp_path, native):
    c = CASES["combo_jsonl"]
    sample = make_sample(tmp_path / "s", c["ext"], c["sample_in"], _rows(c["ref"](c["sample_in"])))
    gen = generate("dyna", sample, tmp_path / "gen", native)
    pygen = generate("dyna", sample, tmp_path / "genpy", "python")
    data = write_file(tmp_path / "data.jsonl", "jsonl", c["new_in"])
    py_rows = run_module("python", pygen, "dyna", data, buffer=4, work=tmp_path)
    h = BUILDERS[native](gen, "dyna", tmp_path)
    check(h.run(data, buffer=4), py_rows, "jsonl")


def test_native_custom_module_name(tmp_path, native):
    sample = _simple_sample(tmp_path, "jsonl")
    gen = generate("pre_proc2", sample, tmp_path / "gen", native)
    h = BUILDERS[native](gen, "pre_proc2", tmp_path)
    _, out = _sample_rows()
    assert_rows(h.run(sample / "input.jsonl", buffer=3), out)


# ---------------------------------------------------------------- stateful behaviour

RUST_CASES = ["cumsum_csv", "avg3_jsonl", "sum10_jsonl", "session_change_jsonl", "hysteresis_jsonl",
              "drop_before_retry_jsonl", "dedupe_keep_first_csv", "combo_jsonl"]


def _stateful(tmp_path, target, name):
    c = CASES[name]
    sample = make_sample(tmp_path / "s", c["ext"], c["sample_in"], _rows(c["ref"](c["sample_in"])))
    gen = generate("dyna", sample, tmp_path / "gen", target)
    h = BUILDERS[target](gen, "dyna", tmp_path)
    data = write_file(tmp_path / f"data.{c['ext']}", c["ext"], c["new_in"])
    return c, sample, h, data, _rows(c["ref"](c["new_in"]))


def _stateful_checks(tmp_path, c, sample, h, data, expected):
    ext = c["ext"]
    # reproduces the sample
    check(h.run(sample / f"input.{ext}", buffer=2), _rows(c["ref"](c["sample_in"])), ext)
    # generalises, independent of buffer
    for buffer in (1, 3, 1024):
        check(h.run(data, buffer=buffer), expected, ext)
    # open() resets the stream/state of the same object
    check(h.run(data, buffer=3, reopen=5), expected, ext)
    # resume across processes via cache_dir
    cache = tmp_path / "cache"
    collected = []
    for k in (1, 2, 7, 13):
        part = h.run(data, buffer=3, cache_dir=cache, limit=k)
        assert len(part) == k
        collected += part
    collected += h.run(data, buffer=3, cache_dir=cache)
    check(collected, expected, ext)
    # spec scenario: buffer=4, 5 rows then the rest
    cache2 = tmp_path / "cache2"
    first = h.run(data, buffer=4, cache_dir=cache2, limit=5)
    assert len(first) == 5
    check(first + h.run(data, buffer=4, cache_dir=cache2), expected, ext)
    # a complete cached run, rerun, and uncached run agree
    cache3 = tmp_path / "cache3"
    check(h.run(data, buffer=2, cache_dir=cache3), expected, ext)
    check(h.run(data, buffer=2, cache_dir=cache3), expected, ext)
    assert any(p.is_file() for p in cache3.rglob("*")), "no files written to cache_dir"


@pytest.mark.parametrize("name", sorted(CASES))
def test_cpp_stateful(tmp_path, name):
    _need_cxx()
    _stateful_checks(tmp_path, *_stateful(tmp_path, "cpp", name))


@pytest.mark.parametrize("name", RUST_CASES)
def test_rust_stateful(tmp_path, name):
    _need_cargo()
    _stateful_checks(tmp_path, *_stateful(tmp_path, "rust", name))


@pytest.mark.parametrize("target", ["cpp", "rust"])
def test_native_resume_one_row_at_a_time(tmp_path, target):
    (_need_cxx if target == "cpp" else _need_cargo)()
    c, _, h, data, expected = _stateful(tmp_path, target, "sum10_jsonl")
    cache = tmp_path / "cache"
    collected = []
    for _ in range(12):
        part = h.run(data, buffer=1, cache_dir=cache, limit=1)
        assert len(part) == 1
        collected += part
    collected += h.run(data, buffer=1, cache_dir=cache)
    check(collected, expected, c["ext"])


@pytest.mark.parametrize("target", ["cpp", "rust"])
def test_native_cache_namespaced_per_input_path(tmp_path, target):
    (_need_cxx if target == "cpp" else _need_cargo)()
    c, _, h, data_a, exp_a = _stateful(tmp_path, target, "cumsum_csv")
    rows_b = [{"t": i, "value": (i * 11) % 7 - 2} for i in range(1, 151)]
    data_b = write_file(tmp_path / "b.csv", "csv", rows_b)
    exp_b = _rows(c["ref"](rows_b))
    cache = tmp_path / "cache"
    pa = h.run(data_a, buffer=4, cache_dir=cache, limit=9)
    pb = h.run(data_b, buffer=4, cache_dir=cache, limit=4)
    ra = h.run(data_a, buffer=4, cache_dir=cache)
    rb = h.run(data_b, buffer=4, cache_dir=cache)
    check(pa + ra, exp_a, "csv")
    check(pb + rb, exp_b, "csv")
