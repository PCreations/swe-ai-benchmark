"""Acceptance tests (checkpoint 3): C++ (--cpp) and Rust (--rust) targets.

Every test compiles a small harness against the generated module through the
public API described in the specification (C++: dynamic_preprocessor.h /
DynamicPreprocessor::open/next; Rust: <crate>::api::DynamicPreprocessor with
new/open/Iterator).  The harness prints the rows as JSON so they can be checked
against explicit expectations and against the Python target (identical
semantics across languages).
"""
import json
import math
import os
import shutil
import subprocess
import sys

import pytest

from conftest import (GENERATOR, ROOT, consume, make_sample, run_generator,
                      write_rows)

TIMEOUT = 50

CXX = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
CARGO = shutil.which("cargo")

# ---------------------------------------------------------------------------
# harness sources
# ---------------------------------------------------------------------------
CPP_HARNESS = r"""
#include "dynamic_preprocessor.h"
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>
#include <map>
#include <cmath>

using namespace @MODULE@;

static std::string esc(const std::string& s) {
    std::string o = "\"";
    for (unsigned char c : s) {
        if (c == '"') o += "\\\"";
        else if (c == '\\') o += "\\\\";
        else if (c < 0x20) { char b[8]; std::snprintf(b, sizeof b, "\\u%04x", c); o += b; }
        else o += (char)c;
    }
    return o + "\"";
}

static std::string val(const Value& v) {
    switch (v.type) {
        case ValueType::Null: return "null";
        case ValueType::Bool: return v.bool_value ? "true" : "false";
        case ValueType::Int: return std::to_string(v.int_value);
        case ValueType::Double: {
            if (std::isnan(v.double_value)) return "\"NaN\"";
            if (std::isinf(v.double_value)) return v.double_value > 0 ? "\"Inf\"" : "\"-Inf\"";
            char b[64]; std::snprintf(b, sizeof b, "%.17g", v.double_value);
            std::string s = b;
            if (s.find_first_of(".eE") == std::string::npos) s += ".0";
            return s;
        }
        case ValueType::String: return esc(v.string_value);
    }
    return "\"<bad type>\"";
}

static std::string row_json(const Row& r) {
    std::string o = "{";
    bool first = true;
    for (const auto& kv : r) {
        if (!first) o += ",";
        first = false;
        o += esc(kv.first) + ":" + val(kv.second);
    }
    return o + "}";
}

static void dump(std::vector<std::string>& rows) {
    std::string o = "[";
    for (size_t i = 0; i < rows.size(); ++i) { if (i) o += ","; o += rows[i]; }
    o += "]";
    std::fputs(o.c_str(), stdout);
}

int main(int argc, char** argv) {
    // usage: harness <mode> <path> <buffer> <cache|-> <limit>
    std::string mode = argv[1];
    std::string path = argv[2];
    std::size_t buffer = (std::size_t)std::strtoull(argv[3], nullptr, 10);
    std::string cache = argv[4];
    long limit = std::strtol(argv[5], nullptr, 10);
    DynamicPreprocessor* pre = cache == "-" ? new DynamicPreprocessor(buffer)
                                            : new DynamicPreprocessor(buffer, cache);
    pre->open(path);
    std::vector<std::string> rows;
    Row row;
    if (mode == "reopen") {
        // read `limit` rows, then re-open the same file and read everything
        long n = 0;
        while (n < limit && pre->next(row)) { ++n; }
        pre->open(path);
    }
    while (true) {
        if (mode != "reopen" && limit >= 0 && (long)rows.size() >= limit) break;
        row.clear();
        if (!pre->next(row)) break;
        rows.push_back(row_json(row));
    }
    dump(rows);
    delete pre;
    return 0;
}
"""

RUST_HARNESS = r"""
use @MODULE@::api::{DynamicPreprocessor, Row, Value};

fn esc(s: &str) -> String {
    let mut o = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o.push('"');
    o
}

fn val(v: &Value) -> String {
    match v {
        Value::Null => "null".to_string(),
        Value::Bool(b) => if *b { "true".to_string() } else { "false".to_string() },
        Value::Int(i) => i.to_string(),
        Value::Float(f) => {
            if f.is_nan() { return "\"NaN\"".to_string(); }
            if f.is_infinite() { return if *f > 0.0 { "\"Inf\"".to_string() } else { "\"-Inf\"".to_string() }; }
            let s = format!("{:?}", f);
            if s.contains('.') || s.contains('e') || s.contains('E') { s } else { s + ".0" }
        }
        Value::Str(s) => esc(s),
    }
}

fn row_json(r: &Row) -> String {
    let parts: Vec<String> = r.iter().map(|(k, v)| format!("{}:{}", esc(k), val(v))).collect();
    format!("{{{}}}", parts.join(","))
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let mode = args[1].clone();
    let path = args[2].clone();
    let buffer: usize = args[3].parse().unwrap();
    let cache = args[4].clone();
    let limit: i64 = args[5].parse().unwrap();
    let cache_opt: Option<&str> = if cache == "-" { None } else { Some(cache.as_str()) };
    let mut pre = DynamicPreprocessor::new(buffer, cache_opt);
    pre.open(&path).unwrap();
    let rows: Vec<Row> = if mode == "reopen" {
        let first: Vec<Row> = (&mut pre).take(limit as usize).collect();
        let _ = first;
        pre.open(&path).unwrap();
        pre.collect()
    } else if limit >= 0 {
        pre.take(limit as usize).collect()
    } else {
        pre.collect()
    };
    let parts: Vec<String> = rows.iter().map(row_json).collect();
    print!("[{}]", parts.join(","));
}
"""


# ---------------------------------------------------------------------------
# builders / runners
# ---------------------------------------------------------------------------
def _compile_cpp(gen_dir, module, work):
    src = work / "harness.cpp"
    src.write_text(CPP_HARNESS.replace("@MODULE@", module), encoding="utf-8")
    exe = work / "harness_cpp"
    proc = subprocess.run(
        [CXX, "-std=c++17", "-O1", "-I", str(gen_dir), str(src),
         str(gen_dir / "dynamic_preprocessor.cpp"), "-o", str(exe)],
        capture_output=True, text=True, timeout=TIMEOUT,
    )
    assert proc.returncode == 0, f"C++ compile failed:\n{proc.stdout}\n{proc.stderr}"
    return [str(exe)]


def _compile_rust(gen_dir, module, work):
    proj = work / "harness_rs"
    (proj / "src").mkdir(parents=True)
    (proj / "Cargo.toml").write_text(
        "[package]\nname = \"harness_rs\"\nversion = \"0.1.0\"\nedition = \"2021\"\n\n"
        f"[dependencies]\n{module} = {{ path = {json.dumps(str(gen_dir))} }}\n\n"
        "[workspace]\n",
        encoding="utf-8")
    (proj / "src" / "main.rs").write_text(
        RUST_HARNESS.replace("@MODULE@", module), encoding="utf-8")
    env = dict(os.environ)
    env["CARGO_TARGET_DIR"] = str(work / "target")
    proc = subprocess.run(
        [CARGO, "build", "--offline", "-q"], cwd=str(proj), env=env,
        capture_output=True, text=True, timeout=TIMEOUT,
    )
    assert proc.returncode == 0, f"cargo build failed:\n{proc.stdout}\n{proc.stderr}"
    exe = work / "target" / "debug" / "harness_rs"
    assert exe.exists()
    return [str(exe)]


NATIVE = [
    pytest.param("cpp", marks=pytest.mark.skipif(CXX is None, reason="no C++ compiler")),
    pytest.param("rust", marks=pytest.mark.skipif(CARGO is None, reason="cargo not available")),
]


class NativeGen:
    def __init__(self, tmp_path, lang):
        self.tmp_path = tmp_path
        self.lang = lang
        self.out = tmp_path / "gen"
        self.ref_out = tmp_path / "ref"
        self.module = "dyna"
        self.exe = None

    def build(self, ext, inp, out, in_cols=None, out_cols=None, module="dyna"):
        self.module = module
        sample = make_sample(self.tmp_path, ext, inp, out, in_cols, out_cols)
        run_generator(module, self.out, sample, self.lang)
        run_generator(module, self.ref_out, sample, "python")
        gen_dir = self.out / module
        work = self.tmp_path / "work"
        work.mkdir()
        if self.lang == "cpp":
            self.exe = _compile_cpp(gen_dir, module, work)
        else:
            self.exe = _compile_rust(gen_dir, module, work)
        return self

    def data(self, name, ext, rows, cols=None):
        d = self.tmp_path / "data"
        d.mkdir(exist_ok=True)
        return write_rows(d / name, ext, rows, cols)

    def run(self, path, buffer=1024, cache_dir=None, limit=-1, mode="normal"):
        cache = "-" if cache_dir is None else str(cache_dir)
        proc = subprocess.run(
            self.exe + [mode, str(path), str(buffer), cache, str(limit)],
            capture_output=True, timeout=TIMEOUT, cwd=str(self.tmp_path),
        )
        assert proc.returncode == 0, \
            f"harness failed:\n{proc.stdout!r}\n{proc.stderr.decode('utf-8', 'replace')}"
        return json.loads(proc.stdout.decode("utf-8"))

    def reference(self, path, buffer=1024):
        return consume("python", self.ref_out, self.module, path, buffer=buffer)


@pytest.fixture(params=NATIVE)
def ngen(tmp_path, request):
    return NativeGen(tmp_path, request.param)


# ---------------------------------------------------------------------------
# comparison helpers
# ---------------------------------------------------------------------------
def _norm(v):
    if v is None:
        return ("null",)
    if isinstance(v, bool):
        return ("bool", v)
    if isinstance(v, (int, float)):
        return ("num", round(float(v), 6))
    if isinstance(v, str):
        try:
            f = float(v)
            if math.isfinite(f) and v.strip() == v and v != "":
                return ("numstr", round(f, 6))
        except ValueError:
            pass
        return ("str", v)
    raise TypeError(v)


def norm_rows(rows):
    return [{k: _norm(v) for k, v in r.items()} for r in rows]


def assert_same_as_python(ngen, path, rows, buffer=1024):
    ref = ngen.reference(path, buffer=buffer)
    assert norm_rows(rows) == norm_rows(ref)


def resume_runs(ngen, path, buffer, cuts, cache):
    parts = []
    for k in cuts:
        got = ngen.run(path, buffer=buffer, cache_dir=cache, limit=k)
        assert len(got) == k
        parts += got
    parts += ngen.run(path, buffer=buffer, cache_dir=cache)
    return parts


def prefix_sum(xs):
    out, s = [], 0
    for x in xs:
        s += x
        out.append(s)
    return out


def window(xs, w, fn):
    return [fn(xs[max(0, i - w + 1): i + 1]) for i in range(len(xs))]


def mean(v):
    return sum(v) / len(v)


# ---------------------------------------------------------------------------
# 1. CLI / layout
# ---------------------------------------------------------------------------
PEOPLE_COLS = ["id", "name", "age", "active"]
PEOPLE_IN = [
    ["1", "Alice", "30", "true"], ["2", "Bob", "19", "false"],
    ["3", "Carol", "25", "true"], ["4", "Dan", "18", "true"],
    ["5", "Eve", "40", "false"], ["6", "Frank", "21", "true"],
    ["7", "Grace", "20", "true"], ["8", "Heidi", "55", "true"],
    ["9", "Ivan", "35", "false"], ["10", "Judy", "17", "false"],
]


def keep_people(r):
    return int(r[2]) >= 21 and r[3] == "true"


def _people_sample(tmp_path):
    out = [[r[0], r[1]] for r in PEOPLE_IN if keep_people(r)]
    return make_sample(tmp_path, "csv", PEOPLE_IN, out, PEOPLE_COLS, ["id", "name"])


def test_cpp_layout_and_namespace(tmp_path):
    sample = _people_sample(tmp_path)
    run_generator("dynacpp", tmp_path / "o", sample, "cpp")
    d = tmp_path / "o" / "dynacpp"
    assert (d / "dynamic_preprocessor.h").is_file()
    assert (d / "dynamic_preprocessor.cpp").is_file()
    header = (d / "dynamic_preprocessor.h").read_text(encoding="utf-8")
    assert "namespace dynacpp" in header
    assert "DynamicPreprocessor" in header


def test_rust_layout_and_crate_name(tmp_path):
    sample = _people_sample(tmp_path)
    run_generator("dynars", tmp_path / "o", sample, "rust")
    d = tmp_path / "o" / "dynars"
    cargo = (d / "Cargo.toml").read_text(encoding="utf-8")
    lib = (d / "src" / "lib.rs").read_text(encoding="utf-8")
    assert any(line.replace(" ", "") == 'name="dynars"' for line in cargo.splitlines())
    assert "pub mod api" in lib
    assert "DynamicPreprocessor" in lib


@pytest.mark.parametrize("target", ["cpp", "rust"])
def test_native_generation_byte_identical(tmp_path, target):
    sample = _people_sample(tmp_path)
    a, b = tmp_path / "a", tmp_path / "b"
    run_generator("dyna", a, sample, target)
    run_generator("dyna", b, sample, target)

    def snap(d):
        return {str(p.relative_to(d)): p.read_bytes()
                for p in sorted(d.rglob("*")) if p.is_file()}

    sa = snap(a)
    assert sa
    assert sa == snap(b)


def _run_cli(args):
    return subprocess.run([sys.executable, str(GENERATOR)] + args,
                          capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(ROOT))


def test_cli_requires_exactly_one_target(tmp_path):
    sample = _people_sample(tmp_path)
    base = ["dyna", "--output", str(tmp_path / "o"), "--sample", str(sample)]
    assert _run_cli(base).returncode != 0
    assert _run_cli(base + ["--cpp", "--rust"]).returncode != 0
    assert _run_cli(base + ["--python", "--cpp"]).returncode != 0
    assert _run_cli(base + ["--javascript", "--rust"]).returncode != 0


# ---------------------------------------------------------------------------
# 2. Per-row transforms
# ---------------------------------------------------------------------------
def test_native_filter_and_drop_columns_csv(ngen):
    out = [[r[0], r[1]] for r in PEOPLE_IN if keep_people(r)]
    ngen.build("csv", PEOPLE_IN, out, PEOPLE_COLS, ["id", "name"])
    new = [["100", "Zed", "45", "true"], ["101", "Yan", "12", "true"],
           ["102", "Xia", "60", "false"], ["103", "Wes", "33", "true"],
           ["104", "Val", "10", "false"]]
    p = ngen.data("another.csv", "csv", new, PEOPLE_COLS)
    assert ngen.run(p, buffer=2) == [{"id": "100", "name": "Zed"},
                                     {"id": "103", "name": "Wes"}]


def test_native_csv_values_are_strings(ngen):
    ngen.build("csv", PEOPLE_IN, PEOPLE_IN, PEOPLE_COLS, PEOPLE_COLS)
    new = [["7", "Ann", "3", "false"], ["8", "Béa", "99", "true"]]
    p = ngen.data("d.csv", "csv", new, PEOPLE_COLS)
    assert ngen.run(p) == [
        {"id": "7", "name": "Ann", "age": "3", "active": "false"},
        {"id": "8", "name": "Béa", "age": "99", "active": "true"},
    ]


def test_native_jsonl_value_types_preserved(ngen):
    inp = [
        {"id": i, "amount": a, "flag": f, "note": n, "ratio": r}
        for i, (a, f, n, r) in enumerate([
            (50, True, "a", 0.5), (150, False, None, 1.5), (100, True, "c", 2.25),
            (101, True, None, 3.0), (300, False, "e", 0.125), (5, False, "f", 9.5),
            (999, True, "g", 7.75), (99, False, None, 4.5),
        ])
    ]
    ngen.build("jsonl", inp, [r for r in inp if r["amount"] > 100])
    new = [
        {"id": 50, "amount": 500, "flag": False, "note": None, "ratio": 0.25},
        {"id": 51, "amount": 20, "flag": True, "note": "x", "ratio": 1.0},
        {"id": 52, "amount": 2000, "flag": True, "note": "y \"q\"", "ratio": 6.5},
    ]
    p = ngen.data("d.jsonl", "jsonl", new)
    rows = ngen.run(p)
    assert rows == [new[0], new[2]]
    # int stays Int, float stays Float/Double, bool stays Bool, null stays Null
    assert type(rows[0]["id"]) is int
    assert type(rows[0]["ratio"]) is float
    assert rows[0]["flag"] is False
    assert rows[0]["note"] is None


def test_native_linear_transform(ngen):
    xs = [1, 4, 10, -3, 0, 7]
    inp = [{"k": f"r{i}", "x": x} for i, x in enumerate(xs)]
    ngen.build("jsonl", inp, [{"k": r["k"], "x": 3 * r["x"] - 2} for r in inp])
    p = ngen.data("d.jsonl", "jsonl",
                  [{"k": "a", "x": 100}, {"k": "b", "x": -50}, {"k": "c", "x": 2}])
    rows = ngen.run(p)
    assert [r["k"] for r in rows] == ["a", "b", "c"]
    assert [r["x"] for r in rows] == pytest.approx([298, -152, 4])
    assert set(rows[0]) == {"k", "x"}
    assert_same_as_python(ngen, p, rows)


def test_native_float_linear_new_column_json(ngen):
    cs = [0.0, 100.0, -40.0, 37.5, 20.0]
    inp = [{"city": f"c{i}", "celsius": c} for i, c in enumerate(cs)]
    ngen.build("json", inp,
               [{"city": r["city"], "fahrenheit": r["celsius"] * 1.8 + 32} for r in inp])
    p = ngen.data("d.json", "json", [{"city": "x", "celsius": 10.0},
                                     {"city": "y", "celsius": -10.0}])
    rows = ngen.run(p)
    assert [r["city"] for r in rows] == ["x", "y"]
    assert [r["fahrenheit"] for r in rows] == pytest.approx([50.0, 14.0])
    assert "celsius" not in rows[0]


def test_native_string_trim_lower_upper_tsv(ngen):
    cols = ["name", "email", "code"]
    inp = [["  Alice ", "Alice@Example.COM", "ab1"], ["Bob  ", "BOB@X.org", "zz9"],
           [" Carol", "carol@Y.Net", "q7"], ["Dan", "Dan@Z.io", "mm"],
           ["  Eve  ", "EVE@W.COM", "k2"]]
    out = [[n.strip(), e.lower(), c.upper()] for n, e, c in inp]
    ngen.build("tsv", inp, out, cols, cols)
    new = [["   Zoe ", "ZoE@Mail.Com", "xy"], ["Yuri", "YURI@A.B", "a1b2"]]
    p = ngen.data("d.tsv", "tsv", new, cols)
    assert ngen.run(p) == [
        {"name": "Zoe", "email": "zoe@mail.com", "code": "XY"},
        {"name": "Yuri", "email": "yuri@a.b", "code": "A1B2"},
    ]


def test_native_large_file_small_buffer_with_resume(ngen, tmp_path):
    inp = [{"n": i, "parity": "even" if i % 2 == 0 else "odd"} for i in range(12)]
    ngen.build("jsonl", inp, [{"n": r["n"]} for r in inp if r["parity"] == "even"])
    new = [{"n": i, "parity": "even" if i % 2 == 0 else "odd"} for i in range(5000)]
    p = ngen.data("big.jsonl", "jsonl", new)
    exp = [{"n": i} for i in range(0, 5000, 2)]
    assert ngen.run(p, buffer=3) == exp
    cache = tmp_path / "cache"
    assert resume_runs(ngen, p, 3, (1, 700, 13), cache) == exp


# ---------------------------------------------------------------------------
# 3. Prefix / cumulative
# ---------------------------------------------------------------------------
CUM_IN, CUM_OUT = ["t", "value"], ["t", "value", "cumulative"]


def _build_cumsum(ngen):
    vals = [10, 20, 5, 15, 7, 3, 12, 8]
    inp = [[str(i + 1), str(v)] for i, v in enumerate(vals)]
    out = [[r[0], r[1], str(s)] for r, s in zip(inp, prefix_sum(vals))]
    ngen.build("csv", inp, out, CUM_IN, CUM_OUT, module="dynacpp")


def test_native_cumulative_sum_csv(ngen):
    _build_cumsum(ngen)
    vals = [(i * 7) % 23 for i in range(300)]
    p = ngen.data("big.csv", "csv", [[str(i + 1), str(v)] for i, v in enumerate(vals)], CUM_IN)
    for b in (1, 3, 8, 4096):
        rows = ngen.run(p, buffer=b)
        assert [r["t"] for r in rows] == [str(i + 1) for i in range(300)]
        assert [r["value"] for r in rows] == [str(v) for v in vals]
        assert [float(r["cumulative"]) for r in rows] == pytest.approx(prefix_sum(vals))
        assert set(rows[0]) == set(CUM_OUT)
    assert_same_as_python(ngen, p, rows)


@pytest.mark.parametrize("cuts", [(5,), (1, 1, 1), (2, 17, 60)])
def test_native_cumulative_sum_resume(ngen, tmp_path, cuts):
    _build_cumsum(ngen)
    vals = [(i * 7) % 23 for i in range(150)]
    p = ngen.data("big.csv", "csv", [[str(i + 1), str(v)] for i, v in enumerate(vals)], CUM_IN)
    full = ngen.run(p, buffer=4)
    assert resume_runs(ngen, p, 4, cuts, tmp_path / "cache") == full


def test_native_prefix_average_jsonl(ngen, tmp_path):
    xs = [4, 8, 6, 2, 10, 0, 12, 6]
    inp = [{"k": f"r{i}", "x": x} for i, x in enumerate(xs)]
    out = [{"k": r["k"], "x": r["x"], "running_avg": s / (i + 1)}
           for i, (r, s) in enumerate(zip(inp, prefix_sum(xs)))]
    ngen.build("jsonl", inp, out)
    new_x = [(i * 11) % 19 - 4 for i in range(130)]
    p = ngen.data("d.jsonl", "jsonl", [{"k": f"z{i}", "x": x} for i, x in enumerate(new_x)])
    full = ngen.run(p, buffer=5)
    assert [r["x"] for r in full] == new_x
    assert [r["running_avg"] for r in full] == pytest.approx(
        [s / (i + 1) for i, s in enumerate(prefix_sum(new_x))])
    assert_same_as_python(ngen, p, full)
    assert resume_runs(ngen, p, 5, (7, 33), tmp_path / "cache") == full


def test_native_affine_prefix_balance_json(ngen, tmp_path):
    deltas = [5, -3, 10, -20, 7, 1, -4, 9]
    inp = [{"tx": f"t{i}", "delta": d} for i, d in enumerate(deltas)]
    out = [{"tx": r["tx"], "delta": r["delta"], "balance": 100 + s}
           for r, s in zip(inp, prefix_sum(deltas))]
    ngen.build("json", inp, out)
    new_d = [((i * 17) % 31) - 15 for i in range(140)]
    p = ngen.data("d.json", "json", [{"tx": f"u{i}", "delta": d} for i, d in enumerate(new_d)])
    full = ngen.run(p, buffer=6)
    assert [r["tx"] for r in full] == [f"u{i}" for i in range(140)]
    assert [r["balance"] for r in full] == pytest.approx([100 + s for s in prefix_sum(new_d)])
    assert resume_runs(ngen, p, 6, (13, 2, 60), tmp_path / "cache") == full


# ---------------------------------------------------------------------------
# 4. Sliding windows
# ---------------------------------------------------------------------------
def test_native_window_avg3_jsonl(ngen, tmp_path):
    scores = [10, 20, 30, 40, 15, 5, 60, 25, 35]
    inp = [{"id": i + 1, "score": s} for i, s in enumerate(scores)]
    out = [{"id": r["id"], "score": r["score"], "avg3": a}
           for r, a in zip(inp, window(scores, 3, mean))]
    ngen.build("jsonl", inp, out, module="dynars")
    new = [(i * 13) % 50 for i in range(120)]
    p = ngen.data("large.jsonl", "jsonl", [{"id": i + 1, "score": s} for i, s in enumerate(new)])
    exp = window(new, 3, mean)
    for b in (1, 2, 64):
        full = ngen.run(p, buffer=b)
        assert [r["id"] for r in full] == list(range(1, 121))
        assert [r["score"] for r in full] == new
        assert [r["avg3"] for r in full] == pytest.approx(exp)
    assert_same_as_python(ngen, p, full)
    full = ngen.run(p, buffer=2)
    assert resume_runs(ngen, p, 2, (1, 2, 4, 30), tmp_path / "cache") == full


@pytest.mark.parametrize("cuts", [(19,), (21, 3, 9), (8, 8, 8, 8)])
def test_native_window_sum20_resume(ngen, tmp_path, cuts):
    xs = [(i * 13) % 17 + 1 for i in range(45)]
    inp = [{"i": i, "x": x} for i, x in enumerate(xs)]
    ngen.build("jsonl", inp, [{"i": r["i"], "x": r["x"], "sum20": s}
                              for r, s in zip(inp, window(xs, 20, sum))])
    new = [(i * 29) % 41 - 10 for i in range(150)]
    p = ngen.data("d.jsonl", "jsonl", [{"i": i, "x": x} for i, x in enumerate(new)])
    full = ngen.run(p, buffer=8)
    assert [r["i"] for r in full] == list(range(150))
    assert [r["sum20"] for r in full] == pytest.approx(window(new, 20, sum))
    assert resume_runs(ngen, p, 8, cuts, tmp_path / "cache") == full


def test_native_window_predicate_count(ngen, tmp_path):
    statuses = ["ok", "error", "warn", "error", "ok", "ok", "ok", "error",
                "error", "warn", "ok", "ok", "error", "ok", "warn", "ok", "ok", "ok"]
    inp = [{"n": i, "status": s} for i, s in enumerate(statuses)]
    flags = [int(s == "error") for s in statuses]
    ngen.build("jsonl", inp, [{"n": r["n"], "status": r["status"], "errors_last4": c}
                              for r, c in zip(inp, window(flags, 4, sum))])
    cycle = ["error", "ok", "warn", "error", "error", "ok", "ok", "ok", "warn", "ok", "error"]
    new = [{"n": i, "status": cycle[(i * 5) % 11]} for i in range(150)]
    p = ngen.data("d.jsonl", "jsonl", new)
    full = ngen.run(p, buffer=3)
    nf = [int(r["status"] == "error") for r in new]
    assert [r["errors_last4"] for r in full] == pytest.approx(window(nf, 4, sum))
    assert resume_runs(ngen, p, 3, (2, 3, 41), tmp_path / "cache") == full


# ---------------------------------------------------------------------------
# 5. State machines
# ---------------------------------------------------------------------------
def test_native_session_id_on_marker(ngen, tmp_path):
    events = ["login", "click", "click", "logout", "login", "click",
              "login", "click", "click", "logout", "view", "login", "view"]
    inp = [{"seq": i, "event": e} for i, e in enumerate(events)]
    out, sid = [], 0
    for r in inp:
        sid += r["event"] == "login"
        out.append({"seq": r["seq"], "event": r["event"], "session_id": sid})
    ngen.build("jsonl", inp, out)
    body = ["click", "view", "logout", "click", "view", "click"]
    new, i = [], 0
    while len(new) < 150:
        new.append({"seq": len(new), "event": "login"})
        for e in body[: (i % 5) + 1]:
            new.append({"seq": len(new), "event": e})
        i += 1
    exp, sid = [], 0
    for r in new:
        sid += r["event"] == "login"
        exp.append(sid)
    p = ngen.data("d.jsonl", "jsonl", new)
    full = ngen.run(p, buffer=2)
    assert [r["event"] for r in full] == [r["event"] for r in new]
    assert [r["session_id"] for r in full] == pytest.approx(exp)
    assert resume_runs(ngen, p, 2, (1, 1, 9, 30), tmp_path / "cache") == full


def _mode_seq(xs):
    out, mode = [], "low"
    for x in xs:
        if x >= 100:
            mode = "high"
        elif x < 10:
            mode = "low"
        out.append(mode)
    return out


def test_native_mode_hysteresis_labels(ngen, tmp_path):
    xs = [3, 20, 50, 150, 80, 40, 200, 5, 60, 30, 2, 120, 90, 8, 70, 25, 150, 90, 20]
    inp = [{"id": i, "x": x} for i, x in enumerate(xs)]
    ngen.build("jsonl", inp, [{"id": r["id"], "x": r["x"], "mode": m}
                              for r, m in zip(inp, _mode_seq(xs))])
    pool = [2, 20, 40, 150, 60, 90, 5, 20, 200, 40, 60, 8, 90, 120, 30, 5, 50, 70]
    new_x = [3] + [pool[(i * 7) % len(pool)] for i in range(150)]
    p = ngen.data("d.jsonl", "jsonl", [{"id": i, "x": x} for i, x in enumerate(new_x)])
    full = ngen.run(p, buffer=3)
    assert [r["x"] for r in full] == new_x
    assert [r["mode"] for r in full] == _mode_seq(new_x)
    assert resume_runs(ngen, p, 3, (4, 11, 50), tmp_path / "cache") == full


def test_native_segment_id_threshold_tsv(ngen, tmp_path):
    cols_in, cols_out = ["t", "level"], ["t", "level", "segment_id"]
    levels = ["0.1", "0.2", "1.5", "1.6", "0.3", "0.4", "0.2", "1.8", "0.1", "2.0", "1.7", "0.3"]

    def segs(lvls):
        out, seg, prev = [], 1, None
        for lv in lvls:
            hi = float(lv) >= 1.0
            if prev is not None and hi != prev:
                seg += 1
            prev = hi
            out.append(seg)
        return out

    inp = [[str(i + 1), lv] for i, lv in enumerate(levels)]
    out = [[r[0], r[1], str(s)] for r, s in zip(inp, segs(levels))]
    ngen.build("tsv", inp, out, cols_in, cols_out)
    pool = ["0.1", "0.25", "1.5", "1.8", "0.4", "2.0", "2.0", "0.1", "0.1", "1.5"]
    new = [pool[(i * 3 + i // 4) % len(pool)] for i in range(160)]
    p = ngen.data("d.tsv", "tsv", [[str(i + 1), lv] for i, lv in enumerate(new)], cols_in)
    full = ngen.run(p, buffer=4)
    assert [r["level"] for r in full] == new
    assert [float(r["segment_id"]) for r in full] == pytest.approx(segs(new))
    assert_same_as_python(ngen, p, full)
    assert resume_runs(ngen, p, 4, (1, 6, 25), tmp_path / "cache") == full


# ---------------------------------------------------------------------------
# 6. Neighbor-based filtering
# ---------------------------------------------------------------------------
def _drop_dup_and_before_dup(rows):
    out = []
    for i, r in enumerate(rows):
        if r["status"] == "duplicate":
            continue
        if i + 1 < len(rows) and rows[i + 1]["status"] == "duplicate":
            continue
        out.append(r)
    return out


def _build_lookahead(ngen):
    st = ["start", "ok", "ok", "duplicate", "ok", "ok", "duplicate", "duplicate",
          "ok", "start", "ok", "duplicate", "ok", "ok"]
    inp = [{"i": n + 1, "status": s} for n, s in enumerate(st)]
    ngen.build("json", inp, _drop_dup_and_before_dup(inp))


def _lookahead_data(ngen, n):
    pat = ["ok", "start", "duplicate", "ok", "ok", "ok", "duplicate", "duplicate",
           "ok", "duplicate", "start", "ok", "ok"]
    rows = [{"i": k + 1, "status": pat[(k * 4) % len(pat)]} for k in range(n)]
    rows[-1]["status"] = "ok"
    rows[-2]["status"] = "ok"
    return ngen.data("d.json", "json", rows), rows


@pytest.mark.parametrize("cuts", [(1, 1, 1, 1, 1), (2, 7, 19)])
def test_native_lookahead_filter(ngen, tmp_path, cuts):
    _build_lookahead(ngen)
    p, rows = _lookahead_data(ngen, 160)
    exp = _drop_dup_and_before_dup(rows)
    for b in (1, 2, 1000):
        assert ngen.run(p, buffer=b) == exp
    assert resume_runs(ngen, p, 1, cuts, tmp_path / "cache") == exp


def test_native_lookahead_last_row_kept(ngen):
    _build_lookahead(ngen)
    rows = [{"i": 1, "status": "ok"}, {"i": 2, "status": "duplicate"},
            {"i": 3, "status": "ok"}, {"i": 4, "status": "start"}]
    p = ngen.data("short.json", "json", rows)
    assert ngen.run(p, buffer=1) == [{"i": 3, "status": "ok"}, {"i": 4, "status": "start"}]


def test_native_keep_first_of_run(ngen, tmp_path):
    def rule(rows):
        return [r for i, r in enumerate(rows) if i == 0 or r["key"] != rows[i - 1]["key"]]
    inp = [{"n": i * 10, "key": k} for i, k in enumerate("aabcccabbd")]
    ngen.build("jsonl", inp, rule(inp))
    new = [{"n": i, "key": "pqrs"[(i // 2 + i // 5) % 4]} for i in range(150)]
    p = ngen.data("d.jsonl", "jsonl", new)
    exp = rule(new)
    assert ngen.run(p, buffer=2) == exp
    assert resume_runs(ngen, p, 1, (1, 3, 10), tmp_path / "cache") == exp


# ---------------------------------------------------------------------------
# 7. Combinations
# ---------------------------------------------------------------------------
def test_native_combined_rename_linear_constant_cumsum_window(ngen, tmp_path):
    amts = [3, 1, 4, 1, 5, 9, 2, 6, 5, 3]

    def transform(pairs):
        tot = prefix_sum([a for _, a in pairs])
        avg2 = window([a for _, a in pairs], 2, mean)
        return [{"time": ts, "amt_cents": a * 100, "src": "feed", "total": t, "avg2": m}
                for (ts, a), t, m in zip(pairs, tot, avg2)]

    sp = [(1000 + i * 7 + (i % 3), a) for i, a in enumerate(amts)]
    ngen.build("jsonl", [{"ts": ts, "amt": a} for ts, a in sp], transform(sp))
    np_ = [(5000 + i * 3 + (i % 4), (i * 7) % 13) for i in range(120)]
    p = ngen.data("d.jsonl", "jsonl", [{"ts": ts, "amt": a} for ts, a in np_])
    exp = transform(np_)
    full = ngen.run(p, buffer=3)
    assert len(full) == len(exp)
    assert set(full[0]) == {"time", "amt_cents", "src", "total", "avg2"}
    for key in ("time", "amt_cents", "total", "avg2"):
        assert [r[key] for r in full] == pytest.approx([e[key] for e in exp]), key
    assert all(r["src"] == "feed" for r in full)
    assert_same_as_python(ngen, p, full)
    assert resume_runs(ngen, p, 3, (5, 17), tmp_path / "cache") == full


def test_native_filter_with_neighbor_dedup(ngen, tmp_path):
    def rule(rows):
        out = []
        for i, r in enumerate(rows):
            if r["v"] < 0:
                continue
            if i > 0 and r["key"] == rows[i - 1]["key"]:
                continue
            out.append(r)
        return out
    keys = ["a", "a", "b", "n1", "c", "c", "c", "d", "n2", "a", "a", "b", "b"]
    vs = [1, 2, 3, -5, 4, 5, 6, 7, -1, 8, 9, 10, 11]
    inp = [{"key": k, "v": v} for k, v in zip(keys, vs)]
    ngen.build("jsonl", inp, rule(inp))
    new, j = [], 0
    for g in range(40):
        k = "abcde"[g % 5]
        for _ in range((g % 3) + 1):
            new.append({"key": k, "v": j})
            j += 1
        if g % 4 == 1:
            new.append({"key": f"neg{g}", "v": -1 - g})
    p = ngen.data("d.jsonl", "jsonl", new)
    exp = rule(new)
    assert ngen.run(p, buffer=2) == exp
    assert resume_runs(ngen, p, 2, (1, 4, 9), tmp_path / "cache") == exp


# ---------------------------------------------------------------------------
# 8. open() / cache semantics
# ---------------------------------------------------------------------------
def test_native_open_resets_stream_and_state(ngen):
    _build_cumsum(ngen)
    vals = [(i * 7) % 23 for i in range(60)]
    p = ngen.data("big.csv", "csv", [[str(i + 1), str(v)] for i, v in enumerate(vals)], CUM_IN)
    full = ngen.run(p, buffer=4)
    assert ngen.run(p, buffer=4, limit=10, mode="reopen") == full


def test_native_completed_cache_and_no_cache_reruns(ngen, tmp_path):
    _build_cumsum(ngen)
    vals = [(i * 5) % 17 for i in range(80)]
    p = ngen.data("big.csv", "csv", [[str(i + 1), str(v)] for i, v in enumerate(vals)], CUM_IN)
    full = ngen.run(p, buffer=4)
    assert ngen.run(p, buffer=4) == full  # no cache: always from scratch
    cache = tmp_path / "cache"
    assert resume_runs(ngen, p, 4, (30,), cache) == full


def test_native_cache_namespaced_per_input_path(ngen, tmp_path):
    _build_cumsum(ngen)
    v1 = [(i * 7) % 23 for i in range(100)]
    v2 = [(i * 3) % 11 + 100 for i in range(100)]
    p1 = ngen.data("one.csv", "csv", [[str(i + 1), str(v)] for i, v in enumerate(v1)], CUM_IN)
    p2 = ngen.data("two.csv", "csv", [[str(i + 1), str(v)] for i, v in enumerate(v2)], CUM_IN)
    f1, f2 = ngen.run(p1, buffer=6), ngen.run(p2, buffer=6)
    cache = tmp_path / "cache"
    a1 = ngen.run(p1, buffer=6, cache_dir=cache, limit=10)
    b1 = ngen.run(p2, buffer=6, cache_dir=cache, limit=4)
    b2 = ngen.run(p2, buffer=6, cache_dir=cache)
    a2 = ngen.run(p1, buffer=6, cache_dir=cache)
    assert a1 + a2 == f1
    assert b1 + b2 == f2
