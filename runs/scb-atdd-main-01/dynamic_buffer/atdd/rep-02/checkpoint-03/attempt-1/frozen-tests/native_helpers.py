"""Helpers for checkpoint 3: generating, building and running the C++ and
Rust targets through small harness programs that only use the public API
required by the specification. Each harness prints the produced rows as JSON
on stdout so they can be compared with Python-side expectations."""
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GENERATOR = ROOT / "dynamic_buffer.py"
TIMEOUT = 55

LANG_FLAGS = {
    "python": "--python",
    "javascript": "--javascript",
    "cpp": "--cpp",
    "rust": "--rust",
}


def cxx_compiler():
    for name in ("c++", "g++", "clang++"):
        p = shutil.which(name)
        if p:
            return p
    return None


def cargo_bin():
    p = shutil.which("cargo")
    if p:
        return p
    home = Path.home() / ".cargo" / "bin" / "cargo"
    if home.is_file():
        return str(home)
    return None


def require_toolchain(lang):
    if lang == "cpp" and cxx_compiler() is None:
        pytest.skip("no C++ compiler available")
    if lang == "rust" and cargo_bin() is None:
        pytest.skip("cargo not available")


def run_generator(module, outdir, sample_dir, flags):
    return subprocess.run(
        [sys.executable, str(GENERATOR), module, "--output", str(outdir),
         "--sample", str(sample_dir)] + list(flags),
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT),
    )


def generate_lang(sample_dir, outdir, module, lang):
    proc = run_generator(module, outdir, sample_dir, [LANG_FLAGS[lang]])
    assert proc.returncode == 0, f"generator failed:\n{proc.stdout}\n{proc.stderr}"
    return Path(outdir)


# ---------------------------------------------------------------------------
# C++ harness
# ---------------------------------------------------------------------------

CPP_HARNESS = textwrap.dedent(
    r"""
    #include "dynamic_preprocessor.h"

    #include <cmath>
    #include <cstdio>
    #include <cstdlib>
    #include <iostream>
    #include <map>
    #include <string>
    #include <type_traits>
    #include <vector>

    using namespace @MODULE@;

    // Compile-time checks of the required public API shapes.
    static_assert(std::is_same<Row, std::map<std::string, Value>>::value, "Row type");
    static_assert(std::is_same<decltype(Value::type), ValueType>::value, "Value::type");
    static_assert(std::is_same<decltype(Value::bool_value), bool>::value, "bool_value");
    static_assert(std::is_same<decltype(Value::int_value), long long>::value, "int_value");
    static_assert(std::is_same<decltype(Value::double_value), double>::value, "double_value");
    static_assert(std::is_same<decltype(Value::string_value), std::string>::value, "string_value");
    static void (DynamicPreprocessor::*open_ptr)(const std::string&) = &DynamicPreprocessor::open;
    static bool (DynamicPreprocessor::*next_ptr)(Row&) = &DynamicPreprocessor::next;

    static void esc(const std::string& s, std::string& o) {
        o += '"';
        for (unsigned char c : s) {
            if (c == '"') o += "\\\"";
            else if (c == '\\') o += "\\\\";
            else if (c == '\n') o += "\\n";
            else if (c == '\r') o += "\\r";
            else if (c == '\t') o += "\\t";
            else if (c < 0x20) { char b[8]; std::snprintf(b, sizeof b, "\\u%04x", c); o += b; }
            else o += (char)c;
        }
        o += '"';
    }

    static void val(const Value& v, std::string& o) {
        switch (v.type) {
            case ValueType::Null: o += "null"; break;
            case ValueType::Bool: o += v.bool_value ? "true" : "false"; break;
            case ValueType::Int: o += std::to_string(v.int_value); break;
            case ValueType::Double: {
                if (!std::isfinite(v.double_value)) { o += "null"; break; }
                char b[64];
                std::snprintf(b, sizeof b, "%.17g", v.double_value);
                std::string s(b);
                if (s.find_first_of(".eE") == std::string::npos) s += ".0";
                o += s;
                break;
            }
            case ValueType::String: esc(v.string_value, o); break;
        }
    }

    static void dump_rows(const std::vector<Row>& rows, std::string& o) {
        o += '[';
        bool first_row = true;
        for (const Row& r : rows) {
            if (!first_row) o += ',';
            first_row = false;
            o += '{';
            bool first = true;
            for (const auto& kv : r) {
                if (!first) o += ',';
                first = false;
                esc(kv.first, o);
                o += ':';
                val(kv.second, o);
            }
            o += '}';
        }
        o += ']';
    }

    static std::vector<Row> consume(DynamicPreprocessor& pre, long long limit) {
        std::vector<Row> rows;
        Row row;
        while ((limit < 0 || (long long)rows.size() < limit) && pre.next(row)) {
            rows.push_back(row);
        }
        return rows;
    }

    int main(int argc, char** argv) {
        (void)open_ptr; (void)next_ptr;
        if (argc < 6) return 2;
        std::string path = argv[1];
        std::size_t buffer = (std::size_t)std::strtoull(argv[2], nullptr, 10);
        std::string cache = argv[3];
        long long limit = std::strtoll(argv[4], nullptr, 10);
        std::string mode = argv[5];
        std::string out;
        if (cache == "-") {
            DynamicPreprocessor pre(buffer);
            pre.open(path);
            std::vector<Row> rows = consume(pre, limit);
            if (mode == "reopen") {
                pre.open(path);
                std::vector<Row> again = consume(pre, -1);
                out += '[';
                dump_rows(rows, out);
                out += ',';
                dump_rows(again, out);
                out += ']';
            } else {
                dump_rows(rows, out);
            }
        } else {
            DynamicPreprocessor pre(buffer, cache);
            pre.open(path);
            std::vector<Row> rows = consume(pre, limit);
            dump_rows(rows, out);
        }
        std::cout << out;
        std::cout.flush();
        return 0;
    }
    """
)


# ---------------------------------------------------------------------------
# Rust harness
# ---------------------------------------------------------------------------

RUST_HARNESS = textwrap.dedent(
    r"""
    use std::env;
    use std::io::Write;
    use @MODULE@::api::{DynamicPreprocessor, Row, Value};

    fn esc(s: &str, out: &mut String) {
        out.push('"');
        for c in s.chars() {
            match c {
                '"' => out.push_str("\\\""),
                '\\' => out.push_str("\\\\"),
                '\n' => out.push_str("\\n"),
                '\r' => out.push_str("\\r"),
                '\t' => out.push_str("\\t"),
                c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
                c => out.push(c),
            }
        }
        out.push('"');
    }

    fn val(v: &Value, out: &mut String) {
        match v {
            Value::Null => out.push_str("null"),
            Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
            Value::Int(i) => out.push_str(&i.to_string()),
            Value::Float(f) => {
                if f.is_finite() {
                    out.push_str(&format!("{:?}", f));
                } else {
                    out.push_str("null");
                }
            }
            Value::Str(s) => esc(s, out),
        }
    }

    fn dump_rows(rows: &[Row], out: &mut String) {
        out.push('[');
        for (i, r) in rows.iter().enumerate() {
            if i > 0 {
                out.push(',');
            }
            out.push('{');
            for (j, (k, v)) in r.iter().enumerate() {
                if j > 0 {
                    out.push(',');
                }
                esc(k, out);
                out.push(':');
                val(v, out);
            }
            out.push('}');
        }
        out.push(']');
    }

    fn main() {
        let a: Vec<String> = env::args().collect();
        let path = a[1].clone();
        let buffer: usize = a[2].parse().unwrap();
        let cache: Option<&str> = if a[3] == "-" { None } else { Some(a[3].as_str()) };
        let limit: i64 = a[4].parse().unwrap();
        let mode = a[5].clone();
        let mut out = String::new();
        let mut pre: DynamicPreprocessor = DynamicPreprocessor::new(buffer, cache);
        pre.open(&path).unwrap();
        if mode == "reopen" {
            let first: Vec<Row> = pre.by_ref().collect();
            pre.open(&path).unwrap();
            let second: Vec<Row> = pre.by_ref().collect();
            out.push('[');
            dump_rows(&first, &mut out);
            out.push(',');
            dump_rows(&second, &mut out);
            out.push(']');
        } else {
            let rows: Vec<Row> = if limit >= 0 {
                pre.take(limit as usize).collect()
            } else {
                pre.collect()
            };
            dump_rows(&rows, &mut out);
        }
        let stdout = std::io::stdout();
        let mut h = stdout.lock();
        h.write_all(out.as_bytes()).unwrap();
        h.flush().unwrap();
    }
    """
)


class NativeModule:
    """A generated C++/Rust module built together with a JSON-dumping harness."""

    def __init__(self, outdir, module, lang, workdir):
        self.outdir = Path(outdir)
        self.module = module
        self.lang = lang
        self.workdir = Path(workdir)
        self.binary = None

    @property
    def moddir(self):
        return self.outdir / self.module

    def build(self):
        require_toolchain(self.lang)
        self.workdir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        if self.lang == "cpp":
            src = self.workdir / "harness.cpp"
            src.write_text(CPP_HARNESS.replace("@MODULE@", self.module), encoding="utf-8")
            binary = self.workdir / "harness_bin"
            proc = subprocess.run(
                [cxx_compiler(), "-std=c++17", "-O1", "-I", str(self.moddir),
                 str(src), str(self.moddir / "dynamic_preprocessor.cpp"),
                 "-o", str(binary)],
                capture_output=True, text=True, timeout=TIMEOUT,
                cwd=str(self.workdir), env=env,
            )
            assert proc.returncode == 0, f"C++ build failed:\n{proc.stdout}\n{proc.stderr}"
            self.binary = binary
        else:
            cargo = cargo_bin()
            target = self.workdir / "target"
            env["CARGO_TARGET_DIR"] = str(target)
            # Build the generated crate as a library, as the grader does.
            proc = subprocess.run(
                [cargo, "build", "--offline", "--quiet"],
                capture_output=True, text=True, timeout=TIMEOUT,
                cwd=str(self.moddir), env=env,
            )
            assert proc.returncode == 0, f"cargo build failed:\n{proc.stdout}\n{proc.stderr}"
            hdir = self.workdir / "harness"
            (hdir / "src").mkdir(parents=True, exist_ok=True)
            (hdir / "Cargo.toml").write_text(
                "[package]\nname = \"dbharness\"\nversion = \"0.1.0\"\n"
                "edition = \"2021\"\n\n[dependencies]\n"
                f"{self.module} = {{ path = {json.dumps(str(self.moddir))} }}\n\n"
                "[workspace]\n",
                encoding="utf-8",
            )
            (hdir / "src" / "main.rs").write_text(
                RUST_HARNESS.replace("@MODULE@", self.module), encoding="utf-8")
            proc = subprocess.run(
                [cargo, "build", "--offline", "--quiet"],
                capture_output=True, text=True, timeout=TIMEOUT,
                cwd=str(hdir), env=env,
            )
            assert proc.returncode == 0, f"harness build failed:\n{proc.stdout}\n{proc.stderr}"
            exe = "dbharness.exe" if os.name == "nt" else "dbharness"
            self.binary = target / "debug" / exe
        return self

    def run(self, path, buffer=1024, cache_dir=None, limit=-1, mode="run"):
        assert self.binary is not None
        cmd = [str(self.binary), str(path), str(buffer),
               "-" if cache_dir is None else str(cache_dir), str(limit), mode]
        proc = subprocess.run(cmd, capture_output=True, timeout=TIMEOUT,
                              cwd=str(self.workdir))
        assert proc.returncode == 0, (
            f"harness run failed ({proc.returncode}):\n"
            f"{proc.stdout.decode('utf-8', 'replace')}\n"
            f"{proc.stderr.decode('utf-8', 'replace')}")
        return json.loads(proc.stdout.decode("utf-8"))

    def resume(self, path, buffer, cuts, cache_dir):
        """Consume in several separate processes sharing one cache_dir."""
        got = []
        for k in cuts:
            part = self.run(path, buffer=buffer, cache_dir=cache_dir, limit=k)
            assert len(part) == k
            got += part
        got += self.run(path, buffer=buffer, cache_dir=cache_dir)
        return got


def build_native(sample_dir, tmp_path, lang, module="dyna"):
    require_toolchain(lang)
    out = generate_lang(sample_dir, tmp_path / f"gen_{lang}", module, lang)
    return NativeModule(out, module, lang, tmp_path / f"work_{lang}").build()


def approx_rows(rows):
    out = []
    for r in rows:
        out.append({k: (pytest.approx(v) if isinstance(v, float) else v)
                    for k, v in r.items()})
    return out
