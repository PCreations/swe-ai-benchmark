// Harness for a generated Rust crate. `DYNA_NS` is replaced by the module name.
// Usage: runner <buffer> <cache_dir|-> <path>:<limit> [...]
use DYNA_NS::api::{DynamicPreprocessor, Row, Value};
use std::collections::BTreeMap;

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
        Value::Bool(b) => b.to_string(),
        Value::Int(i) => i.to_string(),
        Value::Float(f) => {
            if f.is_finite() { format!("{:?}", f) } else { "null".to_string() }
        }
        Value::Str(s) => esc(s),
    }
}

fn row_json(r: &Row) -> String {
    let typed: &BTreeMap<String, Value> = r;
    let parts: Vec<String> = typed.iter().map(|(k, v)| format!("{}:{}", esc(k), val(v))).collect();
    format!("{{{}}}", parts.join(","))
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let buffer: usize = args[1].parse().unwrap();
    let cache = args[2].clone();
    let reuse = std::env::var("DYNA_REUSE").map(|v| v == "1").unwrap_or(false);
    let mut shared: Option<DynamicPreprocessor> = None;
    let mut runs: Vec<String> = Vec::new();
    for op in &args[3..] {
        let idx = op.rfind(':').unwrap();
        let path = &op[..idx];
        let limit: i64 = op[idx + 1..].parse().unwrap();
        let rows: Vec<Row> = if reuse {
            if shared.is_none() {
                shared = Some(DynamicPreprocessor::new(buffer, if cache == "-" { None } else { Some(cache.as_str()) }));
            }
            let pre = shared.as_mut().unwrap();
            pre.open(path).unwrap();
            if limit < 0 { pre.by_ref().collect() } else { pre.by_ref().take(limit as usize).collect() }
        } else {
            let mut pre = DynamicPreprocessor::new(buffer, if cache == "-" { None } else { Some(cache.as_str()) });
            pre.open(path).unwrap();
            if limit < 0 { pre.collect() } else { pre.take(limit as usize).collect() }
        };
        // Exercise the required derives.
        let cloned = rows.clone();
        assert!(cloned == rows);
        let _ = format!("{:?}", cloned);
        let parts: Vec<String> = rows.iter().map(row_json).collect();
        runs.push(format!("[{}]", parts.join(",")));
    }
    print!("[{}]", runs.join(","));
}
