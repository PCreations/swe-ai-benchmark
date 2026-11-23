#![allow(dead_code, unused_imports, unused_variables, unused_mut, unused_parens)]

pub mod api {
    #[derive(Clone, Debug, PartialEq)]
    pub enum Value {
        Null,
        Bool(bool),
        Int(i64),
        Float(f64),
        Str(String),
    }

    pub type Row = std::collections::BTreeMap<String, Value>;

    /// Streams a data file, applying the inferred (possibly stateful)
    /// transformation. `buffer` bounds the number of rows held in memory;
    /// `cache_dir` enables checkpointing so that an interrupted iteration
    /// resumes exactly where it stopped (including all cross-row state).
    pub struct DynamicPreprocessor {
        inner: crate::rt::Inner,
    }

    impl DynamicPreprocessor {
        pub fn new(buffer: usize, cache_dir: Option<&str>) -> DynamicPreprocessor {
            DynamicPreprocessor {
                inner: crate::rt::Inner::new(buffer, cache_dir),
            }
        }

        /// Open a data file (same format/schema as the sample input).
        pub fn open<P: AsRef<std::path::Path>>(&mut self, path: P) -> std::io::Result<()> {
            self.inner.open(path.as_ref())
        }
    }

    impl Iterator for DynamicPreprocessor {
        type Item = Row;

        fn next(&mut self) -> Option<Row> {
            self.inner.next_row()
        }
    }
}

mod rt {
    use crate::api::{Row, Value};
    use std::collections::BTreeMap;
    use std::collections::VecDeque;
    use std::fs::{self, File, OpenOptions};
    use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom, Write};
    use std::path::{Component, Path, PathBuf};

    const SPEC_JSON: &str = @@SPEC@@;
    const SPEC_SIGNATURE: &str = "@@SIG@@";

    static NULL_V: Value = Value::Null;

    // -----------------------------------------------------------------------
    // JSON
    // -----------------------------------------------------------------------
    #[derive(Clone, Debug)]
    pub enum J {
        N,
        B(bool),
        I(i64),
        D(f64),
        S(String),
        A(Vec<J>),
        O(Vec<(String, J)>),
    }

    impl J {
        fn get(&self, k: &str) -> Option<&J> {
            if let J::O(o) = self {
                for (kk, v) in o.iter().rev() {
                    if kk == k {
                        return Some(v);
                    }
                }
            }
            None
        }

        fn arr(&self) -> &[J] {
            match self {
                J::A(a) => a.as_slice(),
                _ => &[],
            }
        }

        fn is_null(&self) -> bool {
            match self {
                J::N => true,
                _ => false,
            }
        }
    }

    struct JParser<'a> {
        s: &'a [u8],
        p: usize,
    }

    impl<'a> JParser<'a> {
        fn ws(&mut self) {
            while self.p < self.s.len() {
                let c = self.s[self.p];
                if c == b' ' || c == b'\t' || c == b'\n' || c == b'\r' {
                    self.p += 1;
                } else {
                    break;
                }
            }
        }

        fn lit(&mut self, w: &str) -> bool {
            let w = w.as_bytes();
            if self.p + w.len() <= self.s.len() && &self.s[self.p..self.p + w.len()] == w {
                self.p += w.len();
                true
            } else {
                false
            }
        }

        fn hex4(&mut self) -> Result<u32, String> {
            if self.p + 4 > self.s.len() {
                return Err("bad escape".to_string());
            }
            let mut v: u32 = 0;
            for _ in 0..4 {
                let c = self.s[self.p];
                self.p += 1;
                let d: u32 = if c >= b'0' && c <= b'9' {
                    (c - b'0') as u32
                } else if c >= b'a' && c <= b'f' {
                    (c - b'a') as u32 + 10
                } else if c >= b'A' && c <= b'F' {
                    (c - b'A') as u32 + 10
                } else {
                    return Err("bad hex".to_string());
                };
                v = (v << 4) | d;
            }
            Ok(v)
        }

        fn string(&mut self) -> Result<String, String> {
            self.p += 1;
            let mut out: Vec<u8> = Vec::new();
            loop {
                if self.p >= self.s.len() {
                    return Err("unterminated string".to_string());
                }
                let c = self.s[self.p];
                self.p += 1;
                if c == b'"' {
                    break;
                }
                if c != b'\\' {
                    out.push(c);
                    continue;
                }
                if self.p >= self.s.len() {
                    return Err("bad escape".to_string());
                }
                let e = self.s[self.p];
                self.p += 1;
                match e {
                    b'"' => out.push(b'"'),
                    b'\\' => out.push(b'\\'),
                    b'/' => out.push(b'/'),
                    b'b' => out.push(8u8),
                    b'f' => out.push(12u8),
                    b'n' => out.push(b'\n'),
                    b'r' => out.push(b'\r'),
                    b't' => out.push(b'\t'),
                    b'u' => {
                        let mut cp = self.hex4()?;
                        if cp >= 0xD800
                            && cp < 0xDC00
                            && self.p + 6 <= self.s.len()
                            && self.s[self.p] == b'\\'
                            && self.s[self.p + 1] == b'u'
                        {
                            let save = self.p;
                            self.p += 2;
                            let lo = self.hex4()?;
                            if lo >= 0xDC00 && lo < 0xE000 {
                                cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                            } else {
                                self.p = save;
                            }
                        }
                        let ch = std::char::from_u32(cp).unwrap_or('\u{FFFD}');
                        let mut b = [0u8; 4];
                        let enc: &str = ch.encode_utf8(&mut b);
                        out.extend_from_slice(enc.as_bytes());
                    }
                    _ => return Err("bad escape".to_string()),
                }
            }
            Ok(String::from_utf8_lossy(&out).into_owned())
        }

        fn val(&mut self) -> Result<J, String> {
            self.ws();
            if self.p >= self.s.len() {
                return Err("unexpected end of JSON".to_string());
            }
            let c = self.s[self.p];
            if c == b'{' {
                self.p += 1;
                let mut o: Vec<(String, J)> = Vec::new();
                self.ws();
                if self.p < self.s.len() && self.s[self.p] == b'}' {
                    self.p += 1;
                    return Ok(J::O(o));
                }
                loop {
                    self.ws();
                    if self.p >= self.s.len() || self.s[self.p] != b'"' {
                        return Err("expected key".to_string());
                    }
                    let k = self.string()?;
                    self.ws();
                    if self.p >= self.s.len() || self.s[self.p] != b':' {
                        return Err("expected ':'".to_string());
                    }
                    self.p += 1;
                    let v = self.val()?;
                    o.push((k, v));
                    self.ws();
                    if self.p < self.s.len() && self.s[self.p] == b',' {
                        self.p += 1;
                        continue;
                    }
                    if self.p < self.s.len() && self.s[self.p] == b'}' {
                        self.p += 1;
                        break;
                    }
                    return Err("bad object".to_string());
                }
                return Ok(J::O(o));
            }
            if c == b'[' {
                self.p += 1;
                let mut a: Vec<J> = Vec::new();
                self.ws();
                if self.p < self.s.len() && self.s[self.p] == b']' {
                    self.p += 1;
                    return Ok(J::A(a));
                }
                loop {
                    let v = self.val()?;
                    a.push(v);
                    self.ws();
                    if self.p < self.s.len() && self.s[self.p] == b',' {
                        self.p += 1;
                        continue;
                    }
                    if self.p < self.s.len() && self.s[self.p] == b']' {
                        self.p += 1;
                        break;
                    }
                    return Err("bad array".to_string());
                }
                return Ok(J::A(a));
            }
            if c == b'"' {
                let s = self.string()?;
                return Ok(J::S(s));
            }
            if self.lit("true") {
                return Ok(J::B(true));
            }
            if self.lit("false") {
                return Ok(J::B(false));
            }
            if self.lit("null") {
                return Ok(J::N);
            }
            if self.lit("NaN") {
                return Ok(J::D(std::f64::NAN));
            }
            if self.lit("Infinity") {
                return Ok(J::D(std::f64::INFINITY));
            }
            if self.lit("-Infinity") {
                return Ok(J::D(std::f64::NEG_INFINITY));
            }
            let st = self.p;
            let mut is_int = true;
            if self.p < self.s.len() && self.s[self.p] == b'-' {
                self.p += 1;
            }
            let mut nd = 0usize;
            while self.p < self.s.len() && self.s[self.p].is_ascii_digit() {
                self.p += 1;
                nd += 1;
            }
            if nd == 0 {
                return Err("bad JSON value".to_string());
            }
            if self.p < self.s.len() && self.s[self.p] == b'.' {
                is_int = false;
                self.p += 1;
                while self.p < self.s.len() && self.s[self.p].is_ascii_digit() {
                    self.p += 1;
                }
            }
            if self.p < self.s.len() && (self.s[self.p] == b'e' || self.s[self.p] == b'E') {
                is_int = false;
                self.p += 1;
                if self.p < self.s.len() && (self.s[self.p] == b'+' || self.s[self.p] == b'-') {
                    self.p += 1;
                }
                while self.p < self.s.len() && self.s[self.p].is_ascii_digit() {
                    self.p += 1;
                }
            }
            let text = String::from_utf8_lossy(&self.s[st..self.p]).into_owned();
            if is_int {
                if let Ok(i) = text.parse::<i64>() {
                    return Ok(J::I(i));
                }
            }
            match text.parse::<f64>() {
                Ok(d) => Ok(J::D(d)),
                Err(_) => Err("bad number".to_string()),
            }
        }
    }

    fn parse_json(s: &str) -> Result<J, String> {
        let mut p = JParser { s: s.as_bytes(), p: 0 };
        let v = p.val()?;
        p.ws();
        if p.p != p.s.len() {
            return Err("trailing data after JSON value".to_string());
        }
        Ok(v)
    }

    fn write_json_str(out: &mut String, s: &str) {
        out.push('"');
        for ch in s.chars() {
            match ch {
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

    fn write_json(out: &mut String, j: &J) {
        match j {
            J::N => out.push_str("null"),
            J::B(b) => out.push_str(if *b { "true" } else { "false" }),
            J::I(i) => out.push_str(&i.to_string()),
            J::D(d) => out.push_str(&py_repr(*d)),
            J::S(s) => write_json_str(out, s),
            J::A(a) => {
                out.push('[');
                for (k, x) in a.iter().enumerate() {
                    if k > 0 {
                        out.push(',');
                    }
                    write_json(out, x);
                }
                out.push(']');
            }
            J::O(o) => {
                out.push('{');
                for (k, kv) in o.iter().enumerate() {
                    if k > 0 {
                        out.push(',');
                    }
                    write_json_str(out, &kv.0);
                    out.push(':');
                    write_json(out, &kv.1);
                }
                out.push('}');
            }
        }
    }

    // -----------------------------------------------------------------------
    // Python-compatible numerics and string helpers
    // -----------------------------------------------------------------------
    fn py_repr(x: f64) -> String {
        if x.is_nan() {
            return "nan".to_string();
        }
        if x.is_infinite() {
            return if x > 0.0 { "inf".to_string() } else { "-inf".to_string() };
        }
        let full = format!("{:e}", x);
        let neg = full.starts_with('-');
        let t: &str = if neg { &full[1..] } else { &full[..] };
        let epos = match t.find('e') {
            Some(i) => i,
            None => return t.to_string(),
        };
        let exp10: i64 = t[epos + 1..].parse::<i64>().unwrap_or(0);
        let mut digits: String = t[..epos].chars().filter(|c| *c != '.').collect();
        while digits.len() > 1 && digits.ends_with('0') {
            digits.pop();
        }
        let decpt: i64 = exp10 + 1;
        let nd = digits.len() as i64;
        let out: String = if decpt > -4 && decpt <= 16 {
            if decpt <= 0 {
                format!("0.{}{}", "0".repeat((-decpt) as usize), digits)
            } else if decpt >= nd {
                format!("{}{}.0", digits, "0".repeat((decpt - nd) as usize))
            } else {
                format!("{}.{}", &digits[..decpt as usize], &digits[decpt as usize..])
            }
        } else {
            let mut o = digits[..1].to_string();
            if digits.len() > 1 {
                o.push('.');
                o.push_str(&digits[1..]);
            }
            let e = decpt - 1;
            o.push_str(&format!("e{}{:02}", if e < 0 { '-' } else { '+' }, e.abs()));
            o
        };
        if neg {
            format!("-{}", out)
        } else {
            out
        }
    }

    fn int_str(x: f64) -> String {
        let s = format!("{:.0}", x);
        if s == "-0" {
            "0".to_string()
        } else {
            s
        }
    }

    fn fixed_str(x: f64, d: usize) -> String {
        if x.is_nan() {
            return "nan".to_string();
        }
        if x.is_infinite() {
            return if x > 0.0 { "inf".to_string() } else { "-inf".to_string() };
        }
        format!("{:.*}", d, x)
    }

    fn round_half_even(x: f64) -> f64 {
        if !x.is_finite() {
            return x;
        }
        let r = x.round();
        if (x - x.trunc()).abs() == 0.5 {
            2.0 * (x / 2.0).round()
        } else {
            r
        }
    }

    fn py_round(v: f64, d: i64) -> f64 {
        if !v.is_finite() || d > 330 {
            return v;
        }
        if d < 0 {
            let p = 10f64.powi((-d) as i32);
            return round_half_even(v / p) * p;
        }
        fixed_str(v, d as usize).parse::<f64>().unwrap_or(v)
    }

    #[derive(Clone, Copy, Debug)]
    enum Num {
        I(i64),
        F(f64),
    }

    impl Num {
        fn f(self) -> f64 {
            match self {
                Num::I(i) => i as f64,
                Num::F(d) => d,
            }
        }
    }

    fn n_add(a: Num, b: Num) -> Num {
        if let (Num::I(x), Num::I(y)) = (a, b) {
            if let Some(r) = x.checked_add(y) {
                return Num::I(r);
            }
        }
        Num::F(a.f() + b.f())
    }

    fn n_sub(a: Num, b: Num) -> Num {
        if let (Num::I(x), Num::I(y)) = (a, b) {
            if let Some(r) = x.checked_sub(y) {
                return Num::I(r);
            }
        }
        Num::F(a.f() - b.f())
    }

    fn n_mul(a: Num, b: Num) -> Num {
        if let (Num::I(x), Num::I(y)) = (a, b) {
            if let Some(r) = x.checked_mul(y) {
                return Num::I(r);
            }
        }
        Num::F(a.f() * b.f())
    }

    fn n_abs(a: Num) -> Num {
        match a {
            Num::I(x) => Num::I(x.wrapping_abs()),
            Num::F(d) => Num::F(d.abs()),
        }
    }

    fn n_lt(a: Num, b: Num) -> bool {
        match (a, b) {
            (Num::I(x), Num::I(y)) => x < y,
            _ => a.f() < b.f(),
        }
    }

    fn n_le(a: Num, b: Num) -> bool {
        match (a, b) {
            (Num::I(x), Num::I(y)) => x <= y,
            _ => a.f() <= b.f(),
        }
    }

    fn n_eq(a: Num, b: Num) -> bool {
        match (a, b) {
            (Num::I(x), Num::I(y)) => x == y,
            _ => a.f() == b.f(),
        }
    }

    fn num_value(n: Num) -> Value {
        match n {
            Num::I(i) => Value::Int(i),
            Num::F(d) => Value::Float(d),
        }
    }

    fn value_num(v: &Value) -> Num {
        match v {
            Value::Int(i) => Num::I(*i),
            Value::Float(d) => Num::F(*d),
            Value::Bool(b) => Num::I(if *b { 1 } else { 0 }),
            _ => Num::I(0),
        }
    }

    fn is_space_byte(c: u8) -> bool {
        c == b' ' || c == b'\t' || c == b'\n' || c == b'\r' || c == 0x0b || c == 0x0c || (c >= 0x1c && c <= 0x1f)
    }

    fn is_py_space(c: char) -> bool {
        let u = c as u32;
        (u < 0x80 && is_space_byte(u as u8))
            || u == 0x85
            || u == 0xA0
            || u == 0x1680
            || (u >= 0x2000 && u <= 0x200A)
            || u == 0x2028
            || u == 0x2029
            || u == 0x202F
            || u == 0x205F
            || u == 0x3000
    }

    /// Returns the trimmed numeric text if `s` matches
    /// ^\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\s*$
    fn num_str(s: &str) -> Option<&str> {
        let b = s.as_bytes();
        let mut i = 0usize;
        let mut j = b.len();
        while i < j && is_space_byte(b[i]) {
            i += 1;
        }
        while j > i && is_space_byte(b[j - 1]) {
            j -= 1;
        }
        let (start, end) = (i, j);
        if i == j {
            return None;
        }
        if b[i] == b'+' || b[i] == b'-' {
            i += 1;
        }
        let mut d1 = 0usize;
        while i < j && b[i].is_ascii_digit() {
            i += 1;
            d1 += 1;
        }
        if d1 > 0 {
            if i < j && b[i] == b'.' {
                i += 1;
                while i < j && b[i].is_ascii_digit() {
                    i += 1;
                }
            }
        } else {
            if !(i < j && b[i] == b'.') {
                return None;
            }
            i += 1;
            let mut d2 = 0usize;
            while i < j && b[i].is_ascii_digit() {
                i += 1;
                d2 += 1;
            }
            if d2 == 0 {
                return None;
            }
        }
        if i < j && (b[i] == b'e' || b[i] == b'E') {
            i += 1;
            if i < j && (b[i] == b'+' || b[i] == b'-') {
                i += 1;
            }
            let mut d3 = 0usize;
            while i < j && b[i].is_ascii_digit() {
                i += 1;
                d3 += 1;
            }
            if d3 == 0 {
                return None;
            }
        }
        if i != j {
            return None;
        }
        Some(&s[start..end])
    }

    fn to_num(v: &Value) -> Option<Num> {
        match v {
            Value::Int(i) => Some(Num::I(*i)),
            Value::Float(d) => {
                if d.is_finite() {
                    Some(Num::F(*d))
                } else {
                    None
                }
            }
            Value::Str(s) => match num_str(s) {
                Some(t) => {
                    let t2: &str = if t.starts_with('+') { &t[1..] } else { t };
                    let (neg, body) = if t2.starts_with('-') { (true, &t2[1..]) } else { (false, t2) };
                    let mut norm = String::new();
                    if neg {
                        norm.push('-');
                    }
                    if body.starts_with('.') {
                        norm.push('0');
                    }
                    let lower = body.to_ascii_lowercase();
                    match lower.find('e') {
                        Some(ep) => {
                            let mant = &lower[..ep];
                            norm.push_str(mant);
                            if mant.ends_with('.') {
                                norm.push('0');
                            }
                            norm.push_str(&lower[ep..]);
                        }
                        None => {
                            norm.push_str(&lower);
                            if lower.ends_with('.') {
                                norm.push('0');
                            }
                        }
                    }
                    match norm.parse::<f64>() {
                        Ok(d) => Some(Num::F(d)),
                        Err(_) => None,
                    }
                }
                None => None,
            },
            _ => None,
        }
    }

    fn tostr(v: &Value) -> String {
        match v {
            Value::Null => String::new(),
            Value::Bool(b) => (if *b { "true" } else { "false" }).to_string(),
            Value::Int(i) => i.to_string(),
            Value::Float(x) => {
                let x = *x;
                if x.is_finite() && x.floor() == x && x.abs() < 1e21 {
                    int_str(x)
                } else {
                    py_repr(x)
                }
            }
            Value::Str(s) => s.clone(),
        }
    }

    fn veq(a: &Value, b: &Value) -> bool {
        match (a, b) {
            (Value::Null, Value::Null) => true,
            (Value::Null, _) | (_, Value::Null) => false,
            (Value::Bool(x), Value::Bool(y)) => x == y,
            (Value::Bool(_), _) | (_, Value::Bool(_)) => false,
            (Value::Str(x), Value::Str(y)) => x == y,
            (Value::Str(_), _) | (_, Value::Str(_)) => false,
            _ => n_eq(value_num(a), value_num(b)),
        }
    }

    fn py_split(s: &str, sep: &str) -> Vec<String> {
        if sep.is_empty() {
            return vec![s.to_string()];
        }
        s.split(sep).map(|x| x.to_string()).collect()
    }

    // -----------------------------------------------------------------------
    // Spec structures
    // -----------------------------------------------------------------------
    fn truthy(j: Option<&J>) -> bool {
        match j {
            None => false,
            Some(J::N) => false,
            Some(J::B(b)) => *b,
            Some(J::I(i)) => *i != 0,
            Some(J::D(d)) => *d != 0.0,
            Some(J::S(s)) => !s.is_empty(),
            Some(J::A(a)) => !a.is_empty(),
            Some(J::O(o)) => !o.is_empty(),
        }
    }

    fn j_value(j: &J) -> Value {
        match j {
            J::N => Value::Null,
            J::B(b) => Value::Bool(*b),
            J::I(i) => Value::Int(*i),
            J::D(d) => Value::Float(*d),
            J::S(s) => Value::Str(s.clone()),
            _ => {
                let mut s = String::new();
                write_json(&mut s, j);
                Value::Str(s)
            }
        }
    }

    fn j_opt_value(j: Option<&J>) -> Value {
        match j {
            Some(x) => j_value(x),
            None => Value::Null,
        }
    }

    fn j_num(j: Option<&J>, dflt: Num) -> Num {
        match j {
            Some(J::I(i)) => Num::I(*i),
            Some(J::D(d)) => Num::F(*d),
            Some(J::B(b)) => Num::I(if *b { 1 } else { 0 }),
            _ => dflt,
        }
    }

    fn j_str(j: Option<&J>) -> String {
        match j {
            Some(J::S(s)) => s.clone(),
            _ => String::new(),
        }
    }

    fn j_int(j: Option<&J>, dflt: i64) -> i64 {
        match j {
            Some(J::I(i)) => *i,
            Some(J::D(d)) => *d as i64,
            Some(J::B(b)) => {
                if *b {
                    1
                } else {
                    0
                }
            }
            _ => dflt,
        }
    }

    #[derive(Clone, Copy, PartialEq, Debug)]
    enum Cmp {
        Lt,
        Le,
        Gt,
        Ge,
        Eq,
        Ne,
    }

    fn parse_cmp(s: &str) -> Cmp {
        match s {
            "<" => Cmp::Lt,
            "<=" => Cmp::Le,
            ">" => Cmp::Gt,
            ">=" => Cmp::Ge,
            "==" => Cmp::Eq,
            _ => Cmp::Ne,
        }
    }

    fn cmp_num(x: Num, c: Cmp, v: Num) -> bool {
        match c {
            Cmp::Lt => n_lt(x, v),
            Cmp::Le => n_le(x, v),
            Cmp::Gt => n_lt(v, x),
            Cmp::Ge => n_le(v, x),
            Cmp::Eq => n_eq(x, v),
            Cmp::Ne => !n_eq(x, v),
        }
    }

    #[derive(Clone, Copy, PartialEq, Debug)]
    enum FK {
        Const,
        And,
        Or,
        Not,
        Same,
        Edge,
        State,
        Atom,
        Gap,
    }

    #[derive(Clone, Debug)]
    struct Filter {
        k: FK,
        cval: bool,
        args: Vec<Filter>,
        col: String,
        rel: i64,
        neg: bool,
        miss: bool,
        num: bool,
        dir: u8,
        cmp: Cmp,
        value: Value,
        nval: Num,
        absf: bool,
    }

    fn new_filter(k: FK) -> Filter {
        Filter {
            k: k,
            cval: true,
            args: Vec::new(),
            col: String::new(),
            rel: 0,
            neg: false,
            miss: false,
            num: false,
            dir: 0,
            cmp: Cmp::Eq,
            value: Value::Null,
            nval: Num::I(0),
            absf: false,
        }
    }

    fn parse_filter(j: &J) -> Filter {
        let t = j_str(j.get("type"));
        match t.as_str() {
            "const" => {
                let mut f = new_filter(FK::Const);
                f.cval = truthy(j.get("value"));
                f
            }
            "and" | "or" => {
                let mut f = new_filter(if t == "and" { FK::And } else { FK::Or });
                if let Some(a) = j.get("args") {
                    for x in a.arr() {
                        f.args.push(parse_filter(x));
                    }
                }
                f
            }
            "not" => {
                let mut f = new_filter(FK::Not);
                f.args.push(match j.get("arg") {
                    Some(a) => parse_filter(a),
                    None => new_filter(FK::Const),
                });
                f
            }
            "same" => {
                let mut f = new_filter(FK::Same);
                f.col = j_str(j.get("col"));
                f.rel = j_int(j.get("rel"), 0);
                f.neg = truthy(j.get("neg"));
                f.miss = if j.get("miss").is_some() { truthy(j.get("miss")) } else { f.neg };
                f
            }
            "edge" => {
                let mut f = new_filter(FK::Edge);
                f.args.push(match j.get("pred") {
                    Some(a) => parse_filter(a),
                    None => new_filter(FK::Const),
                });
                let d = j_str(j.get("dir"));
                f.dir = if d == "rise" {
                    0
                } else if d == "fall" {
                    1
                } else {
                    2
                };
                f
            }
            "gap" => {
                let mut f = new_filter(FK::Gap);
                f.col = j_str(j.get("col"));
                f.cmp = parse_cmp(&j_str(j.get("cmp")));
                f.nval = j_num(j.get("value"), Num::I(0));
                f.absf = truthy(j.get("abs"));
                f
            }
            "state" => {
                let mut f = new_filter(FK::State);
                f.value = j_opt_value(j.get("value"));
                f.cmp = if j_str(j.get("cmp")) == "==" { Cmp::Eq } else { Cmp::Ne };
                f
            }
            _ => {
                let mut f = new_filter(FK::Atom);
                f.col = j_str(j.get("col"));
                f.cmp = parse_cmp(&j_str(j.get("cmp")));
                f.value = j_opt_value(j.get("value"));
                f.nval = j_num(j.get("value"), Num::I(0));
                f.rel = j_int(j.get("rel"), 0);
                f.num = truthy(j.get("num"));
                f
            }
        }
    }

    fn getf<'a>(r: Option<&'a Row>, col: &str) -> &'a Value {
        match r {
            Some(m) => match m.get(col) {
                Some(v) => v,
                None => &NULL_V,
            },
            None => &NULL_V,
        }
    }

    fn eval_filter(f: &Filter, r: &Row, p: Option<&Row>, n: Option<&Row>, s: Option<&Value>) -> bool {
        match f.k {
            FK::Const => f.cval,
            FK::And => {
                for a in &f.args {
                    if !eval_filter(a, r, p, n, s) {
                        return false;
                    }
                }
                true
            }
            FK::Or => {
                for a in &f.args {
                    if eval_filter(a, r, p, n, s) {
                        return true;
                    }
                }
                false
            }
            FK::Not => !eval_filter(&f.args[0], r, p, n, s),
            FK::Same => {
                let o = if f.rel < 0 { p } else { n };
                match o {
                    None => f.miss,
                    Some(orow) => {
                        let res = veq(getf(Some(r), &f.col), getf(Some(orow), &f.col));
                        if f.neg {
                            !res
                        } else {
                            res
                        }
                    }
                }
            }
            FK::Edge => match p {
                None => false,
                Some(prow) => {
                    let a = eval_filter(&f.args[0], prow, None, None, None);
                    let b = eval_filter(&f.args[0], r, None, None, None);
                    if f.dir == 0 {
                        b && !a
                    } else if f.dir == 1 {
                        a && !b
                    } else {
                        a != b
                    }
                }
            },
            FK::Gap => match p {
                None => false,
                Some(prow) => match (to_num(getf(Some(r), &f.col)), to_num(getf(Some(prow), &f.col))) {
                    (Some(a), Some(b)) => {
                        let mut d = n_sub(a, b);
                        if f.absf {
                            d = n_abs(d);
                        }
                        cmp_num(d, f.cmp, f.nval)
                    }
                    _ => false,
                },
            },
            FK::State => {
                let sv: &Value = match s {
                    Some(v) => v,
                    None => &NULL_V,
                };
                let e = veq(sv, &f.value);
                if f.cmp == Cmp::Eq {
                    e
                } else {
                    !e
                }
            }
            FK::Atom => {
                let src: Option<&Row> = if f.rel == 0 {
                    Some(r)
                } else if f.rel < 0 {
                    p
                } else {
                    n
                };
                let x = getf(src, &f.col);
                if f.num {
                    return match to_num(x) {
                        None => false,
                        Some(xn) => cmp_num(xn, f.cmp, f.nval),
                    };
                }
                let e = veq(x, &f.value);
                if f.cmp == Cmp::Eq {
                    e
                } else {
                    !e
                }
            }
        }
    }

    #[derive(Clone, Debug)]
    struct NumFmt {
        kind: String,
        round: Option<i64>,
        digits: i64,
    }

    fn parse_fmt(j: Option<&J>) -> NumFmt {
        let mut f = NumFmt { kind: String::new(), round: None, digits: 0 };
        if let Some(x) = j {
            f.kind = j_str(x.get("kind"));
            match x.get("round") {
                None | Some(J::N) => {}
                Some(r) => f.round = Some(j_int(Some(r), 0)),
            }
            f.digits = j_int(x.get("digits"), 0);
        }
        f
    }

    fn fmt_num(v: Num, f: &NumFmt) -> Value {
        let mut v = v;
        if let Some(d) = f.round {
            v = match v {
                Num::I(i) => {
                    if d < 0 {
                        Num::I(py_round(i as f64, d) as i64)
                    } else {
                        Num::I(i)
                    }
                }
                Num::F(x) => Num::F(py_round(x, d)),
            };
        }
        match f.kind.as_str() {
            "int" => match v {
                Num::I(i) => Value::Int(i),
                Num::F(x) => Value::Int(round_half_even(x) as i64),
            },
            "num" => Value::Float(v.f()),
            "auto" => match v {
                Num::I(i) => Value::Str(i.to_string()),
                Num::F(x) => {
                    if x.is_finite() && x.floor() == x && x.abs() < 1e21 {
                        Value::Str(int_str(x))
                    } else {
                        Value::Str(py_repr(x))
                    }
                }
            },
            "float" => Value::Str(py_repr(v.f())),
            "fixed" => Value::Str(fixed_str(v.f(), if f.digits > 0 { f.digits as usize } else { 0 })),
            _ => num_value(v),
        }
    }

    #[derive(Clone, Debug)]
    enum Step {
        Strip,
        Lower,
        Upper,
        Split(String, i64),
        Affix(String, String),
        Noop,
    }

    fn parse_steps(j: Option<&J>) -> Vec<Step> {
        let mut out: Vec<Step> = Vec::new();
        if let Some(x) = j {
            for st in x.arr() {
                let a = st.arr();
                let k = if a.is_empty() { String::new() } else { j_str(Some(&a[0])) };
                let step = match k.as_str() {
                    "strip" => Step::Strip,
                    "lower" => Step::Lower,
                    "upper" => Step::Upper,
                    "split" => Step::Split(j_str(a.get(1)), j_int(a.get(2), 0)),
                    "affix" => Step::Affix(j_str(a.get(1)), j_str(a.get(2))),
                    _ => Step::Noop,
                };
                out.push(step);
            }
        }
        out
    }

    fn apply_steps(s: String, steps: &[Step]) -> String {
        let mut s = s;
        for st in steps {
            s = match st {
                Step::Strip => s.trim_matches(is_py_space).to_string(),
                Step::Lower => s.to_lowercase(),
                Step::Upper => s.to_uppercase(),
                Step::Split(sep, idx) => {
                    let parts = py_split(&s, sep);
                    let n = parts.len() as i64;
                    let mut i = *idx;
                    if i < 0 {
                        i += n;
                    }
                    if i >= 0 && i < n {
                        parts[i as usize].clone()
                    } else {
                        String::new()
                    }
                }
                Step::Affix(p, q) => format!("{}{}{}", p, s, q),
                Step::Noop => s,
            };
        }
        s
    }

    #[derive(Clone, Debug)]
    struct Part {
        lit: Option<String>,
        col: String,
        steps: Vec<Step>,
    }

    #[derive(Clone, Debug)]
    struct Column {
        name: String,
        op: String,
        src: String,
        mode: String,
        p: String,
        q: String,
        value: Value,
        steps: Vec<Step>,
        a: Num,
        b: Num,
        fmt: NumFmt,
        parts: Vec<Part>,
        feat: usize,
    }

    #[derive(Clone, Debug)]
    struct KeyItem {
        is_feat: bool,
        feat: usize,
        col: String,
    }

    fn parse_part(j: Option<&J>) -> Vec<KeyItem> {
        let mut v: Vec<KeyItem> = Vec::new();
        if let Some(a) = j {
            for ki in a.arr() {
                if ki.get("feat").is_some() {
                    let fi = j_int(ki.get("feat"), 0);
                    v.push(KeyItem { is_feat: true, feat: if fi > 0 { fi as usize } else { 0 }, col: String::new() });
                } else {
                    v.push(KeyItem { is_feat: false, feat: 0, col: j_str(ki.get("col")) });
                }
            }
        }
        v
    }

    #[derive(Clone, Debug)]
    struct Feature {
        kind: String,
        agg: String,
        src: String,
        pre: bool,
        look: bool,
        part: Vec<KeyItem>,
        l: i64,
        r: i64,
        pre_n: i64,
        desc: bool,
        first: Value,
        w: i64,
        partial: bool,
        pred: Option<Filter>,
        cond: Option<Filter>,
        init: Value,
        step: Num,
        rules: Vec<(Filter, Value)>,
    }

    #[derive(Clone, Debug)]
    pub struct Spec {
        format: String,
        textual: bool,
        filter: Option<Filter>,
        feats: Vec<Feature>,
        pre: Vec<usize>,
        post: Vec<usize>,
        look: Vec<usize>,
        cols: Vec<Column>,
    }

    fn opt_filter(j: Option<&J>) -> Option<Filter> {
        match j {
            None | Some(J::N) => None,
            Some(x) => Some(parse_filter(x)),
        }
    }

    fn build_spec(text: &str) -> Spec {
        let j = parse_json(text).expect("embedded spec is valid JSON");
        let format = j_str(j.get("format"));
        let textual = format == "csv" || format == "tsv";
        let mut sp = Spec {
            format: format,
            textual: textual,
            filter: opt_filter(j.get("filter")),
            feats: Vec::new(),
            pre: Vec::new(),
            post: Vec::new(),
            look: Vec::new(),
            cols: Vec::new(),
        };
        if let Some(fe) = j.get("features") {
            for x in fe.arr() {
                let w = x.get("W");
                let mut rules: Vec<(Filter, Value)> = Vec::new();
                if let Some(ru) = x.get("rules") {
                    for r in ru.arr() {
                        let ra = r.arr();
                        if ra.len() >= 2 {
                            rules.push((parse_filter(&ra[0]), j_value(&ra[1])));
                        }
                    }
                }
                let f = Feature {
                    kind: j_str(x.get("kind")),
                    agg: j_str(x.get("agg")),
                    src: j_str(x.get("src")),
                    pre: j_str(x.get("stage")) == "pre",
                    look: j_str(x.get("stage")) == "look",
                    part: parse_part(x.get("part")),
                    l: j_int(x.get("L"), 0),
                    r: j_int(x.get("R"), 0),
                    pre_n: if x.get("pre").is_some() { j_int(x.get("pre"), -1) } else { -1 },
                    desc: truthy(x.get("desc")),
                    first: match x.get("first") {
                        Some(v) => j_value(v),
                        None => Value::Int(0),
                    },
                    w: if truthy(w) { j_int(w, 1) } else { 1 },
                    partial: match x.get("partial") {
                        Some(p) => truthy(Some(p)),
                        None => true,
                    },
                    pred: opt_filter(x.get("pred")),
                    cond: opt_filter(x.get("cond")),
                    init: j_opt_value(x.get("init")),
                    step: j_num(x.get("step"), Num::I(1)),
                    rules: rules,
                };
                sp.feats.push(f);
            }
        }
        for k in 0..sp.feats.len() {
            if sp.feats[k].pre {
                sp.pre.push(k);
            } else if sp.feats[k].look {
                sp.look.push(k);
            } else {
                sp.post.push(k);
            }
        }
        if let Some(cs) = j.get("columns") {
            for x in cs.arr() {
                let mut parts: Vec<Part> = Vec::new();
                if let Some(ps) = x.get("parts") {
                    for pj in ps.arr() {
                        if pj.get("lit").is_some() {
                            parts.push(Part { lit: Some(j_str(pj.get("lit"))), col: String::new(), steps: Vec::new() });
                        } else {
                            parts.push(Part { lit: None, col: j_str(pj.get("col")), steps: parse_steps(pj.get("steps")) });
                        }
                    }
                }
                let feat = j_int(x.get("feat"), 0);
                let c = Column {
                    name: j_str(x.get("name")),
                    op: j_str(x.get("op")),
                    src: j_str(x.get("src")),
                    mode: j_str(x.get("mode")),
                    p: j_str(x.get("p")),
                    q: j_str(x.get("q")),
                    value: j_opt_value(x.get("value")),
                    steps: parse_steps(x.get("steps")),
                    a: j_num(x.get("a"), Num::I(1)),
                    b: j_num(x.get("b"), Num::I(0)),
                    fmt: parse_fmt(x.get("format")),
                    parts: parts,
                    feat: if feat > 0 { feat as usize } else { 0 },
                };
                sp.cols.push(c);
            }
        }
        sp
    }

    fn missing(sp: &Spec) -> Value {
        if sp.textual {
            Value::Str(String::new())
        } else {
            Value::Null
        }
    }

    fn eval_column(sp: &Spec, c: &Column, r: &Row, fv: &[Value]) -> Value {
        match c.op.as_str() {
            "copy" => getf(Some(r), &c.src).clone(),
            "const" => c.value.clone(),
            "str" => {
                let v = getf(Some(r), &c.src);
                match v {
                    Value::Null => Value::Null,
                    _ => Value::Str(apply_steps(tostr(v), &c.steps)),
                }
            }
            "linear" => match to_num(getf(Some(r), &c.src)) {
                None => missing(sp),
                Some(x) => fmt_num(n_add(n_mul(c.a, x), c.b), &c.fmt),
            },
            "concat" => {
                let mut out = String::new();
                for p in &c.parts {
                    match &p.lit {
                        Some(l) => out.push_str(l),
                        None => out.push_str(&apply_steps(tostr(getf(Some(r), &p.col)), &p.steps)),
                    }
                }
                Value::Str(out)
            }
            "feat" => {
                let fvk: &Value = match fv.get(c.feat) {
                    Some(v) => v,
                    None => &NULL_V,
                };
                match c.mode.as_str() {
                    "linear" => match to_num(fvk) {
                        None => missing(sp),
                        Some(x) => fmt_num(n_add(n_mul(c.a, x), c.b), &c.fmt),
                    },
                    "affix" => Value::Str(format!("{}{}{}", c.p, tostr(fvk), c.q)),
                    _ => fvk.clone(),
                }
            }
            _ => Value::Null,
        }
    }

    fn nsum(q: &VecDeque<Option<Num>>) -> (Num, usize) {
        let mut s = Num::I(0);
        let mut c = Num::I(0);
        let mut cnt = 0usize;
        for ox in q.iter() {
            if let Some(x) = *ox {
                cnt += 1;
                let t = n_add(s, x);
                if n_le(n_abs(x), n_abs(s)) {
                    c = n_add(c, n_add(n_sub(s, t), x));
                } else {
                    c = n_add(c, n_add(n_sub(x, t), s));
                }
                s = t;
            }
        }
        (n_add(s, c), cnt)
    }

    // -----------------------------------------------------------------------
    // Engine
    // -----------------------------------------------------------------------
    #[derive(Clone, Debug)]
    struct LItem {
        seq: i64,
        v: Value,
    }

    #[derive(Clone, Debug)]
    struct FState {
        s: Num,
        c: i64,
        q: VecDeque<Option<Num>>,
        v: Value,
        // look-stage (partitioned) state
        sg: BTreeMap<String, (Value, Row)>,
        pc: BTreeMap<String, (Num, i64)>,
        cw: BTreeMap<String, (VecDeque<LItem>, i64)>,
        gg: BTreeMap<String, Vec<LItem>>,
        gc: BTreeMap<String, String>,
    }

    fn new_fstate(v: Value) -> FState {
        FState {
            s: Num::I(0),
            c: 0,
            q: VecDeque::new(),
            v: v,
            sg: BTreeMap::new(),
            pc: BTreeMap::new(),
            cw: BTreeMap::new(),
            gg: BTreeMap::new(),
            gc: BTreeMap::new(),
        }
    }

    #[derive(Clone, Debug)]
    struct HEnt {
        rec: Row,
        fv: Vec<Value>,
        need: i64,
    }

    fn is_numv(v: &Value) -> bool {
        match v {
            Value::Int(_) | Value::Float(_) => true,
            _ => false,
        }
    }

    fn val_less(a: &Value, b: &Value) -> bool {
        if is_numv(a) {
            return n_lt(value_num(a), value_num(b));
        }
        match (a, b) {
            (Value::Str(x), Value::Str(y)) => x < y,
            _ => false,
        }
    }

    fn val_ord(a: &Value, b: &Value) -> std::cmp::Ordering {
        if val_less(a, b) {
            std::cmp::Ordering::Less
        } else if val_less(b, a) {
            std::cmp::Ordering::Greater
        } else {
            std::cmp::Ordering::Equal
        }
    }

    fn wagg(agg: &str, vals: &[Value], i: usize, desc: bool) -> Value {
        if agg == "rn" {
            return Value::Int(i as i64 + 1);
        }
        if agg == "rn_end" {
            return Value::Int((vals.len() - i) as i64);
        }
        if agg == "rank" || agg == "dense_rank" {
            let c = &vals[i];
            let cn = is_numv(c);
            let cs = match c {
                Value::Str(_) => true,
                _ => false,
            };
            if !cn && !cs {
                return Value::Null;
            }
            let mut better: Vec<Value> = Vec::new();
            for v in vals.iter() {
                let vn = is_numv(v);
                let vs = match v {
                    Value::Str(_) => true,
                    _ => false,
                };
                if (cn && !vn) || (cs && !vs) {
                    continue;
                }
                let b = if desc { val_less(c, v) } else { val_less(v, c) };
                if b {
                    better.push(v.clone());
                }
            }
            if agg == "rank" {
                return Value::Int(better.len() as i64 + 1);
            }
            better.sort_by(|x, y| val_ord(x, y));
            let mut d: i64 = 0;
            for k in 0..better.len() {
                if k == 0 || val_less(&better[k - 1], &better[k]) {
                    d += 1;
                }
            }
            return Value::Int(d + 1);
        }
        let mut nums: VecDeque<Option<Num>> = VecDeque::new();
        for v in vals.iter() {
            if is_numv(v) {
                nums.push_back(Some(value_num(v)));
            }
        }
        if agg == "count" {
            return Value::Int(nums.len() as i64);
        }
        if nums.is_empty() {
            return Value::Null;
        }
        if agg == "sum" || agg == "mean" {
            let (s, cnt) = nsum(&nums);
            if agg == "sum" {
                return num_value(s);
            }
            return Value::Float(s.f() / (cnt as f64));
        }
        let mut ns: Vec<Num> = Vec::new();
        for x in nums.iter() {
            if let Some(n) = *x {
                ns.push(n);
            }
        }
        if agg == "min" {
            let mut m = ns[0];
            for &x in ns.iter() {
                if n_lt(x, m) {
                    m = x;
                }
            }
            return num_value(m);
        }
        if agg == "max" {
            let mut m = ns[0];
            for &x in ns.iter() {
                if n_lt(m, x) {
                    m = x;
                }
            }
            return num_value(m);
        }
        if agg == "median" {
            ns.sort_by(|x, y| {
                if n_lt(*x, *y) {
                    std::cmp::Ordering::Less
                } else if n_lt(*y, *x) {
                    std::cmp::Ordering::Greater
                } else {
                    std::cmp::Ordering::Equal
                }
            });
            return num_value(ns[(ns.len() - 1) / 2]);
        }
        Value::Null
    }

    fn look_key(f: &Feature, rec: &Row, fv: &[Value], n: i64) -> String {
        let m = if n < 0 { f.part.len() } else { std::cmp::min(n as usize, f.part.len()) };
        let mut o = String::from("[");
        for k in 0..m {
            if k > 0 {
                o.push(',');
            }
            let it = &f.part[k];
            if it.is_feat {
                let v: &Value = if it.feat < fv.len() { &fv[it.feat] } else { &NULL_V };
                write_value(&mut o, v);
            } else {
                write_value(&mut o, getf(Some(rec), &it.col));
            }
        }
        o.push(']');
        o
    }

    fn look_value(f: &Feature, rec: &Row) -> Value {
        if f.src.is_empty() {
            return Value::Null;
        }
        let x = getf(Some(rec), &f.src);
        if let Some(n) = to_num(x) {
            return num_value(n);
        }
        if let Value::Str(st) = x {
            if !st.is_empty() {
                return x.clone();
            }
        }
        Value::Null
    }

    #[derive(Clone, Debug)]
    struct Pend {
        rec: Row,
        fv: Vec<Value>,
    }

    #[derive(Clone, Debug)]
    pub struct EState {
        a: Option<Row>,
        pend: Option<Pend>,
        lk: Option<Row>,
        fs: Vec<FState>,
        n: i64,
        h0: i64,
        h: VecDeque<HEnt>,
    }

    fn fresh_state(sp: &Spec) -> EState {
        let mut fs: Vec<FState> = Vec::new();
        for f in &sp.feats {
            let v = if f.kind == "cum" || f.kind == "win" { Value::Null } else { f.init.clone() };
            fs.push(new_fstate(v));
        }
        EState { a: None, pend: None, lk: None, fs: fs, n: 0, h0: 0, h: VecDeque::new() }
    }

    fn feat_step(f: &Feature, st: &mut FState, r: &Row, p: Option<&Row>) -> Value {
        if f.kind == "cum" {
            if f.agg == "count" {
                let hit = match &f.pred {
                    None => true,
                    Some(pr) => eval_filter(pr, r, p, None, None),
                };
                if hit {
                    st.c += 1;
                }
                return Value::Int(st.c);
            }
            if let Some(x) = to_num(getf(Some(r), &f.src)) {
                st.s = n_add(st.s, x);
                st.c += 1;
            }
            if f.agg == "sum" {
                return num_value(st.s);
            }
            if st.c != 0 {
                return Value::Float(st.s.f() / (st.c as f64));
            }
            return Value::Null;
        }
        if f.kind == "win" {
            let v: Option<Num> = if f.agg == "count" {
                let hit = match &f.pred {
                    None => true,
                    Some(pr) => eval_filter(pr, r, p, None, None),
                };
                Some(Num::I(if hit { 1 } else { 0 }))
            } else {
                to_num(getf(Some(r), &f.src))
            };
            st.q.push_back(v);
            while (st.q.len() as i64) > f.w {
                st.q.pop_front();
            }
            if !f.partial && (st.q.len() as i64) < f.w {
                return Value::Null;
            }
            let (s, cnt) = nsum(&st.q);
            if f.agg == "mean" {
                if cnt > 0 {
                    return Value::Float(s.f() / (cnt as f64));
                }
                return Value::Null;
            }
            return num_value(s);
        }
        if f.kind == "seg" {
            let hit = match &f.cond {
                None => false,
                Some(cd) => eval_filter(cd, r, p, None, Some(&st.v)),
            };
            if hit {
                st.v = num_value(n_add(value_num(&st.v), f.step));
            }
            return st.v.clone();
        }
        if f.kind == "mode" {
            let cur = st.v.clone();
            for rl in &f.rules {
                if eval_filter(&rl.0, r, p, None, Some(&cur)) {
                    st.v = rl.1.clone();
                    break;
                }
            }
            return st.v.clone();
        }
        Value::Null
    }

    fn make_row(sp: &Spec, rec: &Row, fv: &[Value]) -> Row {
        let mut out = Row::new();
        for c in &sp.cols {
            out.insert(c.name.clone(), eval_column(sp, c, rec, fv));
        }
        out
    }

    fn final_row(sp: &Spec, st: &mut EState, pend: &Pend, nxt: Option<&Row>, outs: &mut Vec<Row>) {
        if let Some(flt) = &sp.filter {
            if !eval_filter(flt, &pend.rec, st.a.as_ref(), nxt, None) {
                return;
            }
        }
        let mut fv: Vec<Value> = pend.fv.clone();
        if !sp.post.is_empty() {
            for &k in &sp.post {
                let v = {
                    let lk: Option<&Row> = st.lk.as_ref();
                    let fs: &mut FState = &mut st.fs[k];
                    feat_step(&sp.feats[k], fs, &pend.rec, lk)
                };
                fv[k] = v;
            }
            st.lk = Some(pend.rec.clone());
        }
        if !sp.look.is_empty() {
            look_push(sp, st, pend.rec.clone(), fv, outs);
            return;
        }
        outs.push(make_row(sp, &pend.rec, &fv));
    }

    fn push(sp: &Spec, st: &mut EState, rec: Row) -> Vec<Row> {
        let mut fv: Vec<Value> = vec![Value::Null; sp.feats.len()];
        {
            let prev: Option<&Row> = match &st.pend {
                Some(p) => Some(&p.rec),
                None => None,
            };
            for &k in &sp.pre {
                let fs: &mut FState = &mut st.fs[k];
                fv[k] = feat_step(&sp.feats[k], fs, &rec, prev);
            }
        }
        let old: Option<Pend> = st.pend.take();
        let mut outs: Vec<Row> = Vec::new();
        if let Some(o) = &old {
            final_row(sp, st, o, Some(&rec), &mut outs);
        }
        st.a = match old {
            Some(o) => Some(o.rec),
            None => None,
        };
        st.pend = Some(Pend { rec: rec, fv: fv });
        outs
    }

    fn finish(sp: &Spec, st: &mut EState) -> Vec<Row> {
        let mut outs: Vec<Row> = Vec::new();
        if let Some(old) = st.pend.take() {
            final_row(sp, st, &old, None, &mut outs);
            st.a = Some(old.rec);
        }
        if !sp.look.is_empty() && !st.h.is_empty() {
            look_finish(sp, st);
            drain(sp, st, &mut outs);
        }
        outs
    }

    fn resolve(h: &mut VecDeque<HEnt>, h0: i64, seq: i64, k: usize, v: Value) {
        let e = &mut h[(seq - h0) as usize];
        e.fv[k] = v;
        e.need -= 1;
    }

    fn cwin_eval(f: &Feature, q: &VecDeque<LItem>, j: i64) -> Value {
        let lo = std::cmp::max(0, j - f.l);
        let hi = std::cmp::min(q.len() as i64, j + f.r + 1);
        if !f.partial && hi - lo < f.l + f.r + 1 {
            return Value::Null;
        }
        let mut w: Vec<Value> = Vec::new();
        let mut x = lo;
        while x < hi {
            w.push(q[x as usize].v.clone());
            x += 1;
        }
        wagg(&f.agg, &w, (j - lo) as usize, f.desc)
    }

    fn grp_close(f: &Feature, k: usize, ls: &mut FState, h: &mut VecDeque<HEnt>, h0: i64, key: &str) {
        let lst: Vec<LItem> = match ls.gg.remove(key) {
            Some(l) => l,
            None => return,
        };
        let vals: Vec<Value> = lst.iter().map(|x| x.v.clone()).collect();
        for (i, it) in lst.iter().enumerate() {
            resolve(h, h0, it.seq, k, wagg(&f.agg, &vals, i, f.desc));
        }
    }

    fn look_push(sp: &Spec, st: &mut EState, rec: Row, fv0: Vec<Value>, outs: &mut Vec<Row>) {
        let seq = st.n;
        st.n += 1;
        let h0 = st.h0;
        st.h.push_back(HEnt { rec: rec, fv: fv0, need: 0 });
        let idx = st.h.len() - 1;
        for &k in &sp.look {
            let f = &sp.feats[k];
            let key: String = look_key(f, &st.h[idx].rec, &st.h[idx].fv, -1);
            if f.kind == "pseg" || f.kind == "pctr" {
                let v: Value = {
                    let cur: &HEnt = &st.h[idx];
                    let prev: Option<&(Value, Row)> = st.fs[k].sg.get(&key);
                    let (pr, ps): (Option<&Row>, Option<&Value>) = match prev {
                        Some(t) => (Some(&t.1), Some(&t.0)),
                        None => (None, None),
                    };
                    if f.kind == "pseg" {
                        match (pr, ps) {
                            (Some(prow), Some(pv)) => {
                                let hit = match &f.cond {
                                    None => false,
                                    Some(cd) => eval_filter(cd, &cur.rec, Some(prow), None, Some(pv)),
                                };
                                if hit {
                                    num_value(n_add(value_num(pv), f.step))
                                } else {
                                    pv.clone()
                                }
                            }
                            _ => f.init.clone(),
                        }
                    } else {
                        let hit = match &f.cond {
                            None => false,
                            Some(cd) => eval_filter(cd, &cur.rec, pr, None, ps),
                        };
                        if hit {
                            f.init.clone()
                        } else {
                            match ps {
                                None => f.first.clone(),
                                Some(pv) => num_value(n_add(value_num(pv), f.step)),
                            }
                        }
                    }
                };
                let recc: Row = st.h[idx].rec.clone();
                st.fs[k].sg.insert(key, (v.clone(), recc));
                st.h[idx].fv[k] = v;
            } else if f.kind == "pcum" {
                let x: Option<Num> = to_num(getf(Some(&st.h[idx].rec), &f.src));
                let v: Value = {
                    let e = st.fs[k].pc.entry(key).or_insert((Num::I(0), 0));
                    if f.agg == "count" {
                        e.1 += 1;
                        Value::Int(e.1)
                    } else {
                        if let Some(xv) = x {
                            e.0 = n_add(e.0, xv);
                            e.1 += 1;
                        }
                        if f.agg == "sum" {
                            num_value(e.0)
                        } else if e.1 != 0 {
                            Value::Float(e.0.f() / (e.1 as f64))
                        } else {
                            Value::Null
                        }
                    }
                };
                st.h[idx].fv[k] = v;
            } else if f.kind == "cwin" {
                let lv: Value = look_value(f, &st.h[idx].rec);
                st.h[idx].need += 1;
                let fsr = &mut st.fs;
                let hr = &mut st.h;
                let e = fsr[k].cw.entry(key).or_insert((VecDeque::new(), 0));
                e.0.push_back(LItem { seq: seq, v: lv });
                e.1 += 1;
                if e.1 > f.r {
                    let j = e.0.len() as i64 - e.1;
                    e.1 -= 1;
                    let val = cwin_eval(f, &e.0, j);
                    let s2 = e.0[j as usize].seq;
                    resolve(hr, h0, s2, k, val);
                }
                let mut drop = e.0.len() as i64 - e.1 - f.l;
                while drop > 0 {
                    e.0.pop_front();
                    drop -= 1;
                }
            } else if f.kind == "grp" {
                let lv: Value = look_value(f, &st.h[idx].rec);
                let pk: Option<String> = if f.pre_n >= 0 {
                    Some(look_key(f, &st.h[idx].rec, &st.h[idx].fv, f.pre_n))
                } else {
                    None
                };
                let fsr = &mut st.fs;
                let hr = &mut st.h;
                let ls: &mut FState = &mut fsr[k];
                if let Some(pks) = pk {
                    let old: Option<String> = ls.gc.get(&pks).cloned();
                    if let Some(o) = old {
                        if o != key && ls.gg.contains_key(&o) {
                            grp_close(f, k, ls, hr, h0, &o);
                        }
                    }
                    ls.gc.insert(pks, key.clone());
                }
                ls.gg.entry(key).or_insert_with(Vec::new).push(LItem { seq: seq, v: lv });
                hr[idx].need += 1;
            }
        }
        drain(sp, st, outs);
    }

    fn look_finish(sp: &Spec, st: &mut EState) {
        let h0 = st.h0;
        for &k in &sp.look {
            let f = &sp.feats[k];
            let fsr = &mut st.fs;
            let hr = &mut st.h;
            let ls: &mut FState = &mut fsr[k];
            if f.kind == "cwin" {
                for (_, e) in ls.cw.iter_mut() {
                    while e.1 > 0 {
                        let j = e.0.len() as i64 - e.1;
                        e.1 -= 1;
                        let val = cwin_eval(f, &e.0, j);
                        let s2 = e.0[j as usize].seq;
                        resolve(hr, h0, s2, k, val);
                    }
                }
            } else if f.kind == "grp" {
                let keys: Vec<String> = ls.gg.keys().cloned().collect();
                for key in keys.iter() {
                    grp_close(f, k, ls, hr, h0, key);
                }
                ls.gc.clear();
            }
        }
    }

    fn drain(sp: &Spec, st: &mut EState, outs: &mut Vec<Row>) {
        loop {
            let ready = match st.h.front() {
                Some(e) => e.need == 0,
                None => false,
            };
            if !ready {
                break;
            }
            if let Some(e) = st.h.pop_front() {
                outs.push(make_row(sp, &e.rec, &e.fv));
            }
            st.h0 += 1;
        }
    }

    // ---- state (de)serialisation ----
    fn write_value(out: &mut String, v: &Value) {
        match v {
            Value::Null => out.push_str("null"),
            Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
            Value::Int(i) => out.push_str(&i.to_string()),
            Value::Float(d) => {
                if d.is_nan() {
                    out.push_str("NaN");
                } else if d.is_infinite() {
                    out.push_str(if *d > 0.0 { "Infinity" } else { "-Infinity" });
                } else {
                    out.push_str(&py_repr(*d));
                }
            }
            Value::Str(s) => write_json_str(out, s),
        }
    }

    fn write_row(out: &mut String, r: Option<&Row>) {
        match r {
            None => out.push_str("null"),
            Some(m) => {
                out.push('{');
                let mut first = true;
                for (k, v) in m.iter() {
                    if !first {
                        out.push(',');
                    }
                    first = false;
                    write_json_str(out, k);
                    out.push(':');
                    write_value(out, v);
                }
                out.push('}');
            }
        }
    }

    fn obj_key(o: &mut String, first: &mut bool, k: &str) {
        if !*first {
            o.push(',');
        }
        *first = false;
        write_json_str(o, k);
        o.push(':');
    }

    fn write_items<'a, I: Iterator<Item = &'a LItem>>(o: &mut String, it: I) {
        o.push('[');
        let mut first = true;
        for x in it {
            if !first {
                o.push(',');
            }
            first = false;
            o.push('[');
            o.push_str(&x.seq.to_string());
            o.push(',');
            write_value(o, &x.v);
            o.push(']');
        }
        o.push(']');
    }

    fn dump_look(o: &mut String, f: &Feature, fs: &FState) {
        let mut first = true;
        if f.kind == "grp" {
            o.push_str("{\"g\":{");
            for (k, v) in fs.gg.iter() {
                obj_key(o, &mut first, k);
                write_items(o, v.iter());
            }
            o.push_str("},\"c\":{");
            first = true;
            for (k, v) in fs.gc.iter() {
                obj_key(o, &mut first, k);
                write_json_str(o, v);
            }
            o.push_str("}}");
            return;
        }
        o.push('{');
        if f.kind == "pseg" || f.kind == "pctr" {
            for (k, v) in fs.sg.iter() {
                obj_key(o, &mut first, k);
                o.push('[');
                write_value(o, &v.0);
                o.push(',');
                write_row(o, Some(&v.1));
                o.push(']');
            }
        } else if f.kind == "pcum" {
            for (k, v) in fs.pc.iter() {
                obj_key(o, &mut first, k);
                o.push('[');
                write_value(o, &num_value(v.0));
                o.push(',');
                o.push_str(&v.1.to_string());
                o.push(']');
            }
        } else if f.kind == "cwin" {
            for (k, v) in fs.cw.iter() {
                obj_key(o, &mut first, k);
                o.push('[');
                write_items(o, v.0.iter());
                o.push(',');
                o.push_str(&v.1.to_string());
                o.push(']');
            }
        }
        o.push('}');
    }

    fn load_items(j: &J) -> Option<VecDeque<LItem>> {
        let mut q: VecDeque<LItem> = VecDeque::new();
        for x in j.arr() {
            let a = x.arr();
            if a.len() != 2 {
                return None;
            }
            q.push_back(LItem { seq: j_int(Some(&a[0]), 0), v: j_value(&a[1]) });
        }
        Some(q)
    }

    fn load_look(x: &J, f: &Feature, fs: &mut FState) -> Option<()> {
        let o = match x {
            J::O(o) => o,
            _ => return None,
        };
        if f.kind == "grp" {
            if let Some(J::O(g)) = x.get("g") {
                for kv in g.iter() {
                    let q = load_items(&kv.1)?;
                    fs.gg.insert(kv.0.clone(), q.into_iter().collect());
                }
            }
            if let Some(J::O(c)) = x.get("c") {
                for kv in c.iter() {
                    fs.gc.insert(kv.0.clone(), j_str(Some(&kv.1)));
                }
            }
            return Some(());
        }
        for kv in o.iter() {
            let a = kv.1.arr();
            if a.len() != 2 {
                return None;
            }
            if f.kind == "pseg" || f.kind == "pctr" {
                let r = j_row(&a[1]).ok()?;
                fs.sg.insert(kv.0.clone(), (j_value(&a[0]), r));
            } else if f.kind == "pcum" {
                fs.pc.insert(kv.0.clone(), (j_num(Some(&a[0]), Num::I(0)), j_int(Some(&a[1]), 0)));
            } else if f.kind == "cwin" {
                let q = load_items(&a[0])?;
                fs.cw.insert(kv.0.clone(), (q, j_int(Some(&a[1]), 0)));
            }
        }
        Some(())
    }

    fn load_oq(text: &str) -> Option<(VecDeque<Row>, i64, i64)> {
        let j = parse_json(text).ok()?;
        let mut q: VecDeque<Row> = VecDeque::new();
        match j.get("oq") {
            Some(J::A(a)) => {
                for r in a.iter() {
                    q.push_back(j_row(r).ok()?);
                }
                Some((q, j_int(j.get("ob"), 0), j_int(j.get("off"), 0)))
            }
            _ => None,
        }
    }

    fn dump_state(sp: &Spec, st: &EState, oq: Option<(&[Row], i64, u64)>) -> String {
        let mut o = String::from("{\"a\":");
        write_row(&mut o, st.a.as_ref());
        o.push_str(",\"p\":");
        match &st.pend {
            Some(p) => {
                o.push('[');
                write_row(&mut o, Some(&p.rec));
                o.push_str(",[");
                for (k, v) in p.fv.iter().enumerate() {
                    if k > 0 {
                        o.push(',');
                    }
                    write_value(&mut o, v);
                }
                o.push_str("]]");
            }
            None => o.push_str("null"),
        }
        o.push_str(",\"l\":");
        write_row(&mut o, st.lk.as_ref());
        o.push_str(",\"f\":[");
        for (k, f) in st.fs.iter().enumerate() {
            if k > 0 {
                o.push(',');
            }
            let kind = sp.feats[k].kind.as_str();
            if kind == "cum" {
                o.push('[');
                write_value(&mut o, &num_value(f.s));
                o.push(',');
                o.push_str(&f.c.to_string());
                o.push(']');
            } else if kind == "win" {
                o.push('[');
                for (i, x) in f.q.iter().enumerate() {
                    if i > 0 {
                        o.push(',');
                    }
                    match x {
                        Some(n) => write_value(&mut o, &num_value(*n)),
                        None => o.push_str("null"),
                    }
                }
                o.push(']');
            } else if sp.feats[k].look {
                dump_look(&mut o, &sp.feats[k], f);
            } else {
                write_value(&mut o, &f.v);
            }
        }
        o.push_str("],\"n\":");
        o.push_str(&st.n.to_string());
        o.push_str(",\"h0\":");
        o.push_str(&st.h0.to_string());
        o.push_str(",\"H\":[");
        for (i, e) in st.h.iter().enumerate() {
            if i > 0 {
                o.push(',');
            }
            o.push('[');
            write_row(&mut o, Some(&e.rec));
            o.push_str(",[");
            for (x, v) in e.fv.iter().enumerate() {
                if x > 0 {
                    o.push(',');
                }
                write_value(&mut o, v);
            }
            o.push_str("],");
            o.push_str(&e.need.to_string());
            o.push(']');
        }
        o.push(']');
        if let Some((rows, ob, off)) = oq {
            o.push_str(",\"off\":");
            o.push_str(&off.to_string());
            o.push_str(",\"ob\":");
            o.push_str(&ob.to_string());
            o.push_str(",\"oq\":[");
            for (i, r) in rows.iter().enumerate() {
                if i > 0 {
                    o.push(',');
                }
                write_row(&mut o, Some(r));
            }
            o.push(']');
        }
        o.push('}');
        o
    }

    fn j_row(j: &J) -> Result<Row, String> {
        match j {
            J::O(o) => {
                let mut r = Row::new();
                for kv in o.iter() {
                    r.insert(kv.0.clone(), j_value(&kv.1));
                }
                Ok(r)
            }
            _ => Err("expected a JSON object".to_string()),
        }
    }

    fn j_opt_row(j: Option<&J>) -> Result<Option<Row>, String> {
        match j {
            None | Some(J::N) => Ok(None),
            Some(x) => Ok(Some(j_row(x)?)),
        }
    }

    fn load_state(sp: &Spec, text: &str) -> Option<EState> {
        let j = parse_json(text).ok()?;
        let a = j_opt_row(j.get("a")).ok()?;
        let lk = j_opt_row(j.get("l")).ok()?;
        let mut pend: Option<Pend> = None;
        if let Some(J::A(pa)) = j.get("p") {
            if pa.len() != 2 {
                return None;
            }
            let rec = j_row(&pa[0]).ok()?;
            let fv: Vec<Value> = pa[1].arr().iter().map(j_value).collect();
            if fv.len() != sp.feats.len() {
                return None;
            }
            pend = Some(Pend { rec: rec, fv: fv });
        }
        let fa = match j.get("f") {
            Some(J::A(x)) => x,
            _ => return None,
        };
        if fa.len() != sp.feats.len() {
            return None;
        }
        let mut fs: Vec<FState> = Vec::new();
        for (k, x) in fa.iter().enumerate() {
            let mut f = new_fstate(Value::Null);
            let kind = sp.feats[k].kind.as_str();
            if kind == "cum" {
                let xa = x.arr();
                if xa.len() != 2 {
                    return None;
                }
                f.s = j_num(Some(&xa[0]), Num::I(0));
                f.c = j_int(Some(&xa[1]), 0);
            } else if kind == "win" {
                for e in x.arr() {
                    if e.is_null() {
                        f.q.push_back(None);
                    } else {
                        f.q.push_back(Some(j_num(Some(e), Num::I(0))));
                    }
                }
            } else if sp.feats[k].look {
                load_look(x, &sp.feats[k], &mut f)?;
            } else {
                f.v = j_value(x);
            }
            fs.push(f);
        }
        let mut h: VecDeque<HEnt> = VecDeque::new();
        for e in j.get("H").map(|x| x.arr()).unwrap_or(&[]) {
            let ea = e.arr();
            if ea.len() != 3 {
                return None;
            }
            let rec = j_row(&ea[0]).ok()?;
            let fv: Vec<Value> = ea[1].arr().iter().map(j_value).collect();
            if fv.len() != sp.feats.len() {
                return None;
            }
            h.push_back(HEnt { rec: rec, fv: fv, need: j_int(Some(&ea[2]), 0) });
        }
        let n = j_int(j.get("n"), 0);
        let h0 = j_int(j.get("h0"), 0);
        Some(EState { a: a, pend: pend, lk: lk, fs: fs, n: n, h0: h0, h: h })
    }

    // -----------------------------------------------------------------------
    // Input readers
    // -----------------------------------------------------------------------
    struct ByteReader {
        r: BufReader<File>,
        pos: u64,
    }

    impl ByteReader {
        fn open(path: &Path, off: u64) -> io::Result<ByteReader> {
            let mut f = File::open(path)?;
            f.seek(SeekFrom::Start(off))?;
            Ok(ByteReader { r: BufReader::with_capacity(1 << 16, f), pos: off })
        }

        fn seek(&mut self, off: u64) -> io::Result<()> {
            self.r.seek(SeekFrom::Start(off))?;
            self.pos = off;
            Ok(())
        }

        fn peek(&mut self) -> io::Result<Option<u8>> {
            let buf = self.r.fill_buf()?;
            if buf.is_empty() {
                Ok(None)
            } else {
                Ok(Some(buf[0]))
            }
        }

        fn get(&mut self) -> io::Result<Option<u8>> {
            let c = self.peek()?;
            if c.is_some() {
                self.r.consume(1);
                self.pos += 1;
            }
            Ok(c)
        }

        fn line(&mut self, out: &mut Vec<u8>) -> io::Result<bool> {
            out.clear();
            let n = self.r.read_until(b'\n', out)?;
            if n == 0 {
                return Ok(false);
            }
            self.pos += n as u64;
            if out.last() == Some(&b'\n') {
                out.pop();
            }
            Ok(true)
        }
    }

    fn rstrip_crlf(b: &mut Vec<u8>) {
        while let Some(&c) = b.last() {
            if c == b'\r' || c == b'\n' {
                b.pop();
            } else {
                break;
            }
        }
    }

    fn parse_csv_line(s: &str, delim: char) -> Vec<String> {
        let cs: Vec<char> = s.chars().collect();
        let mut out: Vec<String> = Vec::new();
        let mut cur = String::new();
        let mut i = 0usize;
        let n = cs.len();
        let mut at_start = true;
        let mut quoted = false;
        while i < n {
            let c = cs[i];
            if quoted {
                if c == '"' {
                    if i + 1 < n && cs[i + 1] == '"' {
                        cur.push('"');
                        i += 2;
                        continue;
                    }
                    quoted = false;
                    i += 1;
                    continue;
                }
                cur.push(c);
                i += 1;
                continue;
            }
            if c == delim {
                out.push(cur.clone());
                cur.clear();
                at_start = true;
                i += 1;
                continue;
            }
            if c == '"' && at_start {
                quoted = true;
                at_start = false;
                i += 1;
                continue;
            }
            at_start = false;
            cur.push(c);
            i += 1;
        }
        out.push(cur);
        out
    }

    struct Source {
        fmt: String,
        delim: char,
        done: bool,
        header: Vec<String>,
        rd: ByteReader,
    }

    fn bad_data(msg: &str) -> io::Error {
        io::Error::new(io::ErrorKind::InvalidData, msg.to_string())
    }

    impl Source {
        fn open(path: &Path, fmt: &str, start: u64) -> io::Result<Source> {
            if fmt == "csv" || fmt == "tsv" {
                let delim = if fmt == "csv" { ',' } else { '\t' };
                let mut rd = ByteReader::open(path, 0)?;
                let mut first: Vec<u8> = Vec::new();
                rd.line(&mut first)?;
                let header_end = rd.pos;
                if first.len() >= 3 && first[0] == 0xEF && first[1] == 0xBB && first[2] == 0xBF {
                    first.drain(0..3);
                }
                rstrip_crlf(&mut first);
                let hl = String::from_utf8_lossy(&first).into_owned();
                let header = if hl.is_empty() { Vec::new() } else { parse_csv_line(&hl, delim) };
                rd.seek(if start > header_end { start } else { header_end })?;
                Ok(Source { fmt: fmt.to_string(), delim: delim, done: false, header: header, rd: rd })
            } else if fmt == "jsonl" || fmt == "json" {
                let mut rd = ByteReader::open(path, start)?;
                if start == 0 {
                    let a = rd.get()?;
                    let b = rd.get()?;
                    let c = rd.get()?;
                    if !(a == Some(0xEF) && b == Some(0xBB) && c == Some(0xBF)) {
                        rd.seek(0)?;
                    }
                }
                Ok(Source { fmt: fmt.to_string(), delim: ',', done: false, header: Vec::new(), rd: rd })
            } else {
                Err(io::Error::new(io::ErrorKind::InvalidInput, format!("unsupported format {}", fmt)))
            }
        }

        fn next(&mut self) -> io::Result<Option<(Row, u64)>> {
            if self.done {
                return Ok(None);
            }
            if self.fmt == "csv" || self.fmt == "tsv" {
                let mut line: Vec<u8> = Vec::new();
                while self.rd.line(&mut line)? {
                    rstrip_crlf(&mut line);
                    if line.is_empty() {
                        continue;
                    }
                    let s = String::from_utf8_lossy(&line).into_owned();
                    let vals = parse_csv_line(&s, self.delim);
                    let mut rec = Row::new();
                    for (k, h) in self.header.iter().enumerate() {
                        let v = if k < vals.len() { vals[k].clone() } else { String::new() };
                        rec.insert(h.clone(), Value::Str(v));
                    }
                    return Ok(Some((rec, self.rd.pos)));
                }
                self.done = true;
                return Ok(None);
            }
            if self.fmt == "jsonl" {
                let mut line: Vec<u8> = Vec::new();
                while self.rd.line(&mut line)? {
                    rstrip_crlf(&mut line);
                    if line.iter().all(|c| is_space_byte(*c)) {
                        continue;
                    }
                    let s = String::from_utf8_lossy(&line).into_owned();
                    let j = parse_json(&s).map_err(|e| bad_data(&e))?;
                    let rec = j_row(&j).map_err(|e| bad_data(&e))?;
                    return Ok(Some((rec, self.rd.pos)));
                }
                self.done = true;
                return Ok(None);
            }
            // JSON array
            let mut c: Option<u8>;
            loop {
                c = self.rd.peek()?;
                match c {
                    Some(b' ') | Some(b'\t') | Some(b'\r') | Some(b'\n') | Some(b',') | Some(b'[') => {
                        self.rd.get()?;
                    }
                    _ => break,
                }
            }
            match c {
                None | Some(b']') => {
                    self.done = true;
                    return Ok(None);
                }
                Some(b'{') => {}
                _ => return Err(bad_data("unexpected data in JSON array")),
            }
            let mut obj: Vec<u8> = Vec::new();
            let mut depth: i64 = 0;
            let mut in_str = false;
            let mut esc = false;
            loop {
                let ch = match self.rd.get()? {
                    Some(x) => x,
                    None => return Err(bad_data("truncated JSON array")),
                };
                obj.push(ch);
                if in_str {
                    if esc {
                        esc = false;
                    } else if ch == b'\\' {
                        esc = true;
                    } else if ch == b'"' {
                        in_str = false;
                    }
                    continue;
                }
                if ch == b'"' {
                    in_str = true;
                } else if ch == b'{' || ch == b'[' {
                    depth += 1;
                } else if ch == b'}' || ch == b']' {
                    depth -= 1;
                    if depth == 0 {
                        break;
                    }
                }
            }
            let s = String::from_utf8_lossy(&obj).into_owned();
            let j = parse_json(&s).map_err(|e| bad_data(&e))?;
            let rec = j_row(&j).map_err(|e| bad_data(&e))?;
            Ok(Some((rec, self.rd.pos)))
        }
    }

    // -----------------------------------------------------------------------
    // Progress checkpoint
    // -----------------------------------------------------------------------
    fn fnv1a(s: &[u8], seed: u64) -> u64 {
        let mut h = seed;
        for &c in s {
            h ^= c as u64;
            h = h.wrapping_mul(1099511628211u64);
        }
        h
    }

    fn hash_hex(s: &[u8]) -> String {
        format!(
            "{:016x}{:016x}",
            fnv1a(s, 14695981039346656037u64),
            fnv1a(s, 0x84222325cbf29ce4u64 ^ 0x5bd1e995u64)
        )
    }

    fn absolute_path(path: &Path) -> PathBuf {
        let joined = if path.is_absolute() {
            path.to_path_buf()
        } else {
            match std::env::current_dir() {
                Ok(cwd) => cwd.join(path),
                Err(_) => path.to_path_buf(),
            }
        };
        let mut out = PathBuf::new();
        for comp in joined.components() {
            match comp {
                Component::CurDir => {}
                Component::ParentDir => {
                    out.pop();
                }
                other => out.push(other.as_os_str()),
            }
        }
        out
    }

    struct Progress {
        f: File,
        n: i64,
    }

    impl Progress {
        fn new(cache_dir: &str, path: &Path, sig: &str) -> io::Result<Progress> {
            let ap = absolute_path(path).to_string_lossy().into_owned();
            let mut key = String::from(sig);
            key.push('\0');
            key.push_str(&ap);
            let hh = hash_hex(key.as_bytes());
            let d = Path::new(cache_dir).join(format!("rs-{}", &hh[..32]));
            fs::create_dir_all(&d)?;
            let size = match fs::metadata(path) {
                Ok(m) => m.len(),
                Err(_) => 0,
            };
            let mut head: Vec<u8> = Vec::new();
            {
                let f = File::open(path)?;
                let mut t = f.take(1u64 << 16);
                t.read_to_end(&mut head)?;
            }
            let mut meta = String::new();
            meta.push_str("{\"head\":\"");
            meta.push_str(&hash_hex(&head));
            meta.push_str("\",\"module\":\"");
            meta.push_str(sig);
            meta.push_str("\",\"path\":");
            write_json_str(&mut meta, &ap);
            meta.push_str(",\"size\":");
            meta.push_str(&size.to_string());
            meta.push('}');
            let meta_path = d.join("meta.json");
            let prog_path = d.join("progress.bin");
            let old: Vec<u8> = fs::read(&meta_path).unwrap_or_default();
            if old.as_slice() != meta.as_bytes() {
                fs::write(&meta_path, meta.as_bytes())?;
                let _ = fs::remove_file(&prog_path);
            }
            let f = OpenOptions::new().read(true).write(true).create(true).open(&prog_path)?;
            Ok(Progress { f: f, n: 0 })
        }

        fn read(&mut self) -> (i64, i64, i64, Option<String>) {
            let mut h = [0u8; 32];
            if self.f.seek(SeekFrom::Start(0)).is_err() || self.f.read_exact(&mut h).is_err() {
                return (0, 0, 0, None);
            }
            let mut vals = [0i64; 4];
            for k in 0..4 {
                let mut b = [0u8; 8];
                b.copy_from_slice(&h[k * 8..k * 8 + 8]);
                vals[k] = i64::from_le_bytes(b);
            }
            let n = vals[3];
            if n < 0 || n > (1i64 << 34) {
                return (0, 0, 0, None);
            }
            self.n = n;
            if n == 0 {
                return (vals[0], vals[1], vals[2], None);
            }
            let mut blob = vec![0u8; n as usize];
            if self.f.read_exact(&mut blob).is_err() {
                return (0, 0, 0, None);
            }
            match String::from_utf8(blob) {
                Ok(s) => (vals[0], vals[1], vals[2], Some(s)),
                Err(_) => (0, 0, 0, None),
            }
        }

        fn write(&mut self, status: i64, count: i64, offset: i64, blob: &str) {
            let mut data: Vec<u8> = Vec::with_capacity(32 + blob.len());
            let hdr: [i64; 4] = [status, count, offset, blob.len() as i64];
            for v in hdr.iter() {
                data.extend_from_slice(&v.to_le_bytes());
            }
            data.extend_from_slice(blob.as_bytes());
            self.n = blob.len() as i64;
            if self.f.seek(SeekFrom::Start(0)).is_ok() {
                let _ = self.f.write_all(&data);
                let _ = self.f.flush();
            }
        }

        fn write_count(&mut self, count: i64, offset: i64) {
            let mut data: Vec<u8> = Vec::with_capacity(32);
            let hdr: [i64; 4] = [0, count, offset, self.n];
            for v in hdr.iter() {
                data.extend_from_slice(&v.to_le_bytes());
            }
            if self.f.seek(SeekFrom::Start(0)).is_ok() {
                let _ = self.f.write_all(&data);
                let _ = self.f.flush();
            }
        }
    }

    // -----------------------------------------------------------------------
    // Preprocessor driver
    // -----------------------------------------------------------------------
    pub struct Inner {
        buffer: usize,
        cache_dir: Option<String>,
        spec: Spec,
        st: EState,
        src: Option<Source>,
        prog: Option<Progress>,
        count: i64,
        skip: i64,
        base: i64,
        last: u64,
        qend: u64,
        oq: VecDeque<Row>,
        phase: u8,
    }

    impl Inner {
        pub fn new(buffer: usize, cache_dir: Option<&str>) -> Inner {
            let spec = build_spec(SPEC_JSON);
            let st = fresh_state(&spec);
            Inner {
                buffer: if buffer == 0 { 1 } else { buffer },
                cache_dir: cache_dir.map(|s| s.to_string()),
                spec: spec,
                st: st,
                src: None,
                prog: None,
                count: 0,
                skip: 0,
                base: 0,
                last: 0,
                qend: 0,
                oq: VecDeque::new(),
                phase: 0,
            }
        }

        pub fn open(&mut self, path: &Path) -> io::Result<()> {
            self.prog = None;
            self.src = None;
            self.phase = 0;
            self.count = 0;
            self.oq.clear();
            self.st = fresh_state(&self.spec);
            let mut offset: i64 = 0;
            self.skip = 0;
            self.base = 0;
            if let Some(cd) = self.cache_dir.clone() {
                let mut prog = Progress::new(&cd, path, SPEC_SIGNATURE)?;
                let (status, count0, off, blob) = prog.read();
                let mut count = count0;
                let mut restored = false;
                let mut ob: i64 = count;
                if status != 0 {
                    count = 0;
                    prog.write(0, 0, 0, "");
                } else if let Some(b) = blob {
                    if let Some(st) = load_state(&self.spec, &b) {
                        self.st = st;
                        restored = true;
                        offset = off;
                        if let Some((q, qob, qoff)) = load_oq(&b) {
                            self.oq = q;
                            ob = qob;
                            offset = qoff;
                        }
                    }
                }
                if restored {
                    self.skip = if count > ob { count - ob } else { 0 };
                } else {
                    self.st = fresh_state(&self.spec);
                    self.oq.clear();
                    self.skip = count;
                    offset = 0;
                }
                self.count = count;
                self.base = count - self.skip;
                self.prog = Some(prog);
            }
            let start: u64 = if offset > 0 { offset as u64 } else { 0 };
            let src = Source::open(path, &self.spec.format, start)?;
            self.src = Some(src);
            self.last = start;
            self.qend = start;
            self.phase = 1;
            Ok(())
        }

        fn save(&mut self, status: i64, offset: u64) {
            if self.prog.is_some() {
                let blob = if status == 0 { dump_state(&self.spec, &self.st, None) } else { String::new() };
                let count = self.count;
                if let Some(p) = self.prog.as_mut() {
                    p.write(status, count, if status == 0 { offset as i64 } else { 0 }, &blob);
                }
            }
        }

        // A full state checkpoint is written at most every CKPT delivered rows;
        // resuming replays the deterministic engine from the last checkpoint.
        const CKPT: i64 = 64;

        fn enqueue(&mut self, rows: Vec<Row>, end: u64) {
            if self.prog.is_some() && self.skip == 0 && self.count - self.base >= Inner::CKPT {
                let count = self.count;
                let blob = dump_state(&self.spec, &self.st, Some((rows.as_slice(), count, end)));
                if let Some(p) = self.prog.as_mut() {
                    p.write(0, count, end as i64, &blob);
                }
                self.base = count;
            }
            for r in rows.into_iter() {
                self.oq.push_back(r);
            }
            self.qend = end;
        }

        fn pop(&mut self) -> Option<Row> {
            while self.skip > 0 && !self.oq.is_empty() {
                self.oq.pop_front();
                self.skip -= 1;
            }
            let r = self.oq.pop_front()?;
            self.count += 1;
            let count = self.count;
            let qend = self.qend;
            if let Some(p) = self.prog.as_mut() {
                p.write_count(count, qend as i64);
            }
            Some(r)
        }

        pub fn next_row(&mut self) -> Option<Row> {
            if let Some(r) = self.pop() {
                return Some(r);
            }
            if self.phase == 1 {
                loop {
                    let item = match self.src.as_mut() {
                        Some(s) => s.next(),
                        None => Ok(None),
                    };
                    let (rec, end) = match item {
                        Ok(Some(x)) => x,
                        Ok(None) => break,
                        Err(e) => panic!("DynamicPreprocessor: {}", e),
                    };
                    self.last = end;
                    let rows = push(&self.spec, &mut self.st, rec);
                    if !rows.is_empty() {
                        self.enqueue(rows, end);
                        if let Some(r) = self.pop() {
                            return Some(r);
                        }
                    }
                }
                self.phase = 2;
                let rows = finish(&self.spec, &mut self.st);
                if !rows.is_empty() {
                    let last = self.last;
                    self.enqueue(rows, last);
                    if let Some(r) = self.pop() {
                        return Some(r);
                    }
                }
            }
            if self.phase == 2 {
                self.save(1, 0);
                self.prog = None;
                self.src = None;
                self.phase = 3;
            }
            None
        }
    }
}
