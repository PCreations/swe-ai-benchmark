#![allow(dead_code)]

pub mod api {
    use std::collections::BTreeMap;
    use std::fs::{self, File};
    use std::io::{BufRead, BufReader, Write};
    use std::path::{Component, Path, PathBuf};

    #[derive(Clone, Debug, PartialEq)]
    pub enum Value {
        Null,
        Bool(bool),
        Int(i64),
        Float(f64),
        Str(String),
    }

    pub type Row = std::collections::BTreeMap<String, Value>;

    const SPEC_TEXT: &str = "@SPEC@";

    // -----------------------------------------------------------------------
    // Internal JSON-like value (spec, rows, persisted state)
    // -----------------------------------------------------------------------

    #[derive(Clone, Debug)]
    enum J {
        Null,
        Bool(bool),
        Int(i64),
        Dbl(f64),
        Str(String),
        Arr(Vec<J>),
        Obj(Vec<(String, J)>),
    }

    static NIL: J = J::Null;

    impl J {
        fn find(&self, key: &str) -> Option<&J> {
            if let J::Obj(items) = self {
                for item in items.iter() {
                    if item.0.as_str() == key {
                        return Some(&item.1);
                    }
                }
            }
            None
        }

        fn find_mut(&mut self, key: &str) -> Option<&mut J> {
            if let J::Obj(items) = self {
                for item in items.iter_mut() {
                    if item.0.as_str() == key {
                        return Some(&mut item.1);
                    }
                }
            }
            None
        }

        fn get(&self, key: &str) -> &J {
            match self.find(key) {
                Some(v) => v,
                None => &NIL,
            }
        }

        fn set(&mut self, key: &str, v: J) {
            if let J::Obj(items) = self {
                let pos = items.iter().position(|item| item.0.as_str() == key);
                match pos {
                    Some(p) => items[p].1 = v,
                    None => items.push((key.to_string(), v)),
                }
            }
        }

        fn s(&self) -> &str {
            match self {
                J::Str(s) => s.as_str(),
                _ => "",
            }
        }

        fn arr(&self) -> &[J] {
            match self {
                J::Arr(a) => a.as_slice(),
                _ => &[],
            }
        }

        fn is_num(&self) -> bool {
            matches!(self, J::Int(_) | J::Dbl(_))
        }

        fn num_d(&self) -> f64 {
            match self {
                J::Int(i) => *i as f64,
                J::Dbl(d) => *d,
                _ => 0.0,
            }
        }

        fn as_int(&self) -> i64 {
            match self {
                J::Int(i) => *i,
                J::Dbl(d) => *d as i64,
                _ => 0,
            }
        }

        fn truthy(&self) -> bool {
            match self {
                J::Null => false,
                J::Bool(b) => *b,
                J::Int(i) => *i != 0,
                J::Dbl(d) => *d != 0.0,
                J::Str(s) => !s.is_empty(),
                J::Arr(a) => !a.is_empty(),
                J::Obj(o) => !o.is_empty(),
            }
        }
    }

    fn new_obj() -> J {
        J::Obj(Vec::new())
    }

    fn add(x: &J, y: &J) -> J {
        match (x, y) {
            (J::Int(a), J::Int(b)) => J::Int(a.wrapping_add(*b)),
            _ => J::Dbl(x.num_d() + y.num_d()),
        }
    }

    fn mul(x: &J, y: &J) -> J {
        match (x, y) {
            (J::Int(a), J::Int(b)) => J::Int(a.wrapping_mul(*b)),
            _ => J::Dbl(x.num_d() * y.num_d()),
        }
    }

    // -----------------------------------------------------------------------
    // JSON parsing / serialisation
    // -----------------------------------------------------------------------

    trait Src {
        fn peek(&mut self) -> Option<u8>;
        fn bump(&mut self) -> Option<u8>;
    }

    struct SliceSrc<'a> {
        b: &'a [u8],
        p: usize,
    }

    impl<'a> Src for SliceSrc<'a> {
        fn peek(&mut self) -> Option<u8> {
            self.b.get(self.p).copied()
        }
        fn bump(&mut self) -> Option<u8> {
            let c = self.b.get(self.p).copied();
            if c.is_some() {
                self.p += 1;
            }
            c
        }
    }

    struct FileSrc {
        r: BufReader<File>,
    }

    impl Src for FileSrc {
        fn peek(&mut self) -> Option<u8> {
            match self.r.fill_buf() {
                Ok(b) => {
                    if b.is_empty() {
                        None
                    } else {
                        Some(b[0])
                    }
                }
                Err(_) => None,
            }
        }
        fn bump(&mut self) -> Option<u8> {
            let c = self.peek();
            if c.is_some() {
                self.r.consume(1);
            }
            c
        }
    }

    fn ws<S: Src>(s: &mut S) {
        while let Some(c) = s.peek() {
            if c == b' ' || c == b'\t' || c == b'\n' || c == b'\r' {
                s.bump();
            } else {
                break;
            }
        }
    }

    fn push_cp(o: &mut Vec<u8>, cp: u32) {
        let ch = std::char::from_u32(cp).unwrap_or('\u{FFFD}');
        let mut b = [0u8; 4];
        o.extend_from_slice(ch.encode_utf8(&mut b).as_bytes());
    }

    fn hex4<S: Src>(s: &mut S) -> Result<u32, String> {
        let mut v: u32 = 0;
        for _ in 0..4 {
            let c = match s.bump() {
                Some(c) => c,
                None => return Err("bad \\u escape".to_string()),
            };
            let d = match (c as char).to_digit(16) {
                Some(d) => d,
                None => return Err("bad \\u escape".to_string()),
            };
            v = v * 16 + d;
        }
        Ok(v)
    }

    fn parse_string<S: Src>(s: &mut S) -> Result<String, String> {
        if s.bump() != Some(b'"') {
            return Err("expected string".to_string());
        }
        let mut o: Vec<u8> = Vec::new();
        loop {
            let c = match s.bump() {
                Some(c) => c,
                None => return Err("unterminated string".to_string()),
            };
            if c == b'"' {
                break;
            }
            if c != b'\\' {
                o.push(c);
                continue;
            }
            let e = match s.bump() {
                Some(e) => e,
                None => return Err("bad escape".to_string()),
            };
            match e {
                b'"' => o.push(b'"'),
                b'\\' => o.push(b'\\'),
                b'/' => o.push(b'/'),
                b'b' => o.push(8u8),
                b'f' => o.push(12u8),
                b'n' => o.push(b'\n'),
                b'r' => o.push(b'\r'),
                b't' => o.push(b'\t'),
                b'u' => {
                    let mut cp = hex4(s)?;
                    if cp >= 0xD800 && cp < 0xDC00 && s.peek() == Some(b'\\') {
                        s.bump();
                        if s.bump() != Some(b'u') {
                            return Err("bad surrogate".to_string());
                        }
                        let lo = hex4(s)?;
                        if lo >= 0xDC00 && lo < 0xE000 {
                            cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                        } else {
                            push_cp(&mut o, cp);
                            cp = lo;
                        }
                    }
                    push_cp(&mut o, cp);
                }
                _ => return Err("bad escape".to_string()),
            }
        }
        Ok(String::from_utf8_lossy(&o).into_owned())
    }

    fn parse_word<S: Src>(s: &mut S) -> String {
        let mut w = String::new();
        while let Some(d) = s.peek() {
            if d.is_ascii_alphabetic() {
                w.push(d as char);
                s.bump();
            } else {
                break;
            }
        }
        w
    }

    fn parse_value<S: Src>(s: &mut S) -> Result<J, String> {
        ws(s);
        let c = match s.peek() {
            Some(c) => c,
            None => return Err("unexpected end of input".to_string()),
        };
        if c == b'{' {
            s.bump();
            let mut o = new_obj();
            ws(s);
            if s.peek() == Some(b'}') {
                s.bump();
                return Ok(o);
            }
            loop {
                ws(s);
                let key = parse_string(s)?;
                ws(s);
                if s.bump() != Some(b':') {
                    return Err("expected ':'".to_string());
                }
                let v = parse_value(s)?;
                o.set(&key, v);
                ws(s);
                match s.bump() {
                    Some(b',') => continue,
                    Some(b'}') => break,
                    _ => return Err("expected ',' or '}'".to_string()),
                }
            }
            return Ok(o);
        }
        if c == b'[' {
            s.bump();
            let mut items: Vec<J> = Vec::new();
            ws(s);
            if s.peek() == Some(b']') {
                s.bump();
                return Ok(J::Arr(items));
            }
            loop {
                items.push(parse_value(s)?);
                ws(s);
                match s.bump() {
                    Some(b',') => continue,
                    Some(b']') => break,
                    _ => return Err("expected ',' or ']'".to_string()),
                }
            }
            return Ok(J::Arr(items));
        }
        if c == b'"' {
            return Ok(J::Str(parse_string(s)?));
        }
        if c.is_ascii_alphabetic() {
            let w = parse_word(s);
            return match w.as_str() {
                "true" => Ok(J::Bool(true)),
                "false" => Ok(J::Bool(false)),
                "null" => Ok(J::Null),
                "NaN" => Ok(J::Dbl(f64::NAN)),
                "Infinity" => Ok(J::Dbl(f64::INFINITY)),
                _ => Err(format!("bad literal {}", w)),
            };
        }
        let mut t = String::new();
        let mut flt = false;
        while let Some(d) = s.peek() {
            if d.is_ascii_digit() || d == b'-' || d == b'+' {
                t.push(d as char);
                s.bump();
            } else if d == b'.' || d == b'e' || d == b'E' {
                flt = true;
                t.push(d as char);
                s.bump();
            } else {
                break;
            }
        }
        if t == "-" && s.peek() == Some(b'I') {
            let w = parse_word(s);
            if w == "Infinity" {
                return Ok(J::Dbl(f64::NEG_INFINITY));
            }
            return Err("bad literal".to_string());
        }
        if t.is_empty() {
            return Err("unexpected character".to_string());
        }
        if !flt {
            if let Ok(i) = t.parse::<i64>() {
                return Ok(J::Int(i));
            }
        }
        match t.parse::<f64>() {
            Ok(d) => Ok(J::Dbl(d)),
            Err(e) => Err(e.to_string()),
        }
    }

    fn parse_text(text: &str) -> Result<J, String> {
        let mut src = SliceSrc { b: text.as_bytes(), p: 0 };
        parse_value(&mut src)
    }

    fn esc_json(v: &str, o: &mut String) {
        o.push('"');
        for c in v.chars() {
            match c {
                '"' => o.push_str("\\\""),
                '\\' => o.push_str("\\\\"),
                '\n' => o.push_str("\\n"),
                '\r' => o.push_str("\\r"),
                '\t' => o.push_str("\\t"),
                c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
                c => o.push(c),
            }
        }
        o.push('"');
    }

    fn dump(v: &J, o: &mut String) {
        match v {
            J::Null => o.push_str("null"),
            J::Bool(b) => o.push_str(if *b { "true" } else { "false" }),
            J::Int(i) => o.push_str(&i.to_string()),
            J::Dbl(d) => {
                if !d.is_finite() {
                    o.push_str("null");
                } else {
                    let t = format!("{:?}", d);
                    o.push_str(&t);
                    if !t.contains('.') && !t.contains('e') && !t.contains('E') {
                        o.push_str(".0");
                    }
                }
            }
            J::Str(s) => esc_json(s, o),
            J::Arr(a) => {
                o.push('[');
                for (n, x) in a.iter().enumerate() {
                    if n > 0 {
                        o.push(',');
                    }
                    dump(x, o);
                }
                o.push(']');
            }
            J::Obj(items) => {
                let mut idx: Vec<usize> = (0..items.len()).collect();
                idx.sort_by(|x, y| items[*x].0.cmp(&items[*y].0));
                o.push('{');
                for (n, k) in idx.iter().enumerate() {
                    if n > 0 {
                        o.push(',');
                    }
                    esc_json(&items[*k].0, o);
                    o.push(':');
                    dump(&items[*k].1, o);
                }
                o.push('}');
            }
        }
    }

    fn dumps(v: &J) -> String {
        let mut o = String::new();
        dump(v, &mut o);
        o
    }

    // -----------------------------------------------------------------------
    // Python-compatible string / numeric helpers
    // -----------------------------------------------------------------------

    fn is_space(c: char) -> bool {
        let u = c as u32;
        (u >= 9 && u <= 13)
            || (u >= 0x1C && u <= 0x20)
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

    fn strip(s: &str) -> &str {
        s.trim_matches(is_space)
    }

    fn match_num(s: &str) -> bool {
        let b = s.as_bytes();
        let len = b.len();
        let mut n = 0usize;
        let dig = |p: usize| p < len && b[p].is_ascii_digit();
        if n < len && (b[n] == b'+' || b[n] == b'-') {
            n += 1;
        }
        if dig(n) {
            while dig(n) {
                n += 1;
            }
            if n < len && b[n] == b'.' {
                n += 1;
                while dig(n) {
                    n += 1;
                }
            }
        } else if n < len && b[n] == b'.' {
            n += 1;
            if !dig(n) {
                return false;
            }
            while dig(n) {
                n += 1;
            }
        } else {
            return false;
        }
        if n < len && (b[n] == b'e' || b[n] == b'E') {
            n += 1;
            if n < len && (b[n] == b'+' || b[n] == b'-') {
                n += 1;
            }
            if !dig(n) {
                return false;
            }
            while dig(n) {
                n += 1;
            }
        }
        n == len
    }

    fn to_num(v: &J) -> Option<J> {
        match v {
            J::Int(_) | J::Dbl(_) => Some(v.clone()),
            J::Str(s) => {
                let t = strip(s);
                if match_num(t) {
                    match t.parse::<f64>() {
                        Ok(d) => Some(J::Dbl(d)),
                        Err(_) => None,
                    }
                } else {
                    None
                }
            }
            _ => None,
        }
    }

    fn same(x: &J, y: &J) -> bool {
        match (x, y) {
            (J::Bool(a), J::Bool(b)) => a == b,
            (J::Bool(_), _) | (_, J::Bool(_)) => false,
            (J::Null, J::Null) => true,
            (J::Null, _) | (_, J::Null) => false,
            (J::Int(a), J::Int(b)) => a == b,
            (J::Str(a), J::Str(b)) => a == b,
            (J::Arr(_), J::Arr(_)) | (J::Obj(_), J::Obj(_)) => dumps(x) == dumps(y),
            _ => {
                if x.is_num() && y.is_num() {
                    x.num_d() == y.num_d()
                } else {
                    false
                }
            }
        }
    }

    fn py_repr(y: f64) -> String {
        if y.is_nan() {
            return "nan".to_string();
        }
        if y.is_infinite() {
            return if y > 0.0 { "inf".to_string() } else { "-inf".to_string() };
        }
        if y == 0.0 {
            return if y.is_sign_negative() { "-0.0".to_string() } else { "0.0".to_string() };
        }
        let e = format!("{:e}", y);
        let (mant, exps) = match e.find('e') {
            Some(p) => (e[..p].to_string(), e[p + 1..].to_string()),
            None => (e.clone(), "0".to_string()),
        };
        let exp10: i32 = exps.parse().unwrap_or(0);
        let neg = mant.starts_with('-');
        let mut digits: String = mant.chars().filter(|c| c.is_ascii_digit()).collect();
        while digits.len() > 1 && digits.ends_with('0') {
            digits.pop();
        }
        let decpt = exp10 + 1;
        let nd = digits.len() as i32;
        let body = if decpt <= -4 || decpt > 16 {
            let mut b = digits[..1].to_string();
            if digits.len() > 1 {
                b.push('.');
                b.push_str(&digits[1..]);
            }
            b.push_str(&format!("e{}{:02}", if exp10 < 0 { '-' } else { '+' }, exp10.abs()));
            b
        } else if decpt <= 0 {
            format!("0.{}{}", "0".repeat((-decpt) as usize), digits)
        } else if decpt >= nd {
            format!("{}{}.0", digits, "0".repeat((decpt - nd) as usize))
        } else {
            let p = decpt as usize;
            format!("{}.{}", &digits[..p], &digits[p..])
        };
        if neg {
            format!("-{}", body)
        } else {
            body
        }
    }

    fn fmt_num(y: &J) -> String {
        if let J::Int(i) = y {
            return i.to_string();
        }
        let d = y.num_d();
        if d.is_finite() && d == d.trunc() && d.abs() < 1e16 {
            return (d as i64).to_string();
        }
        py_repr(d)
    }

    fn round10(y: f64) -> f64 {
        if !y.is_finite() {
            return y;
        }
        match format!("{:.10}", y).parse::<f64>() {
            Ok(v) => v,
            Err(_) => y,
        }
    }

    fn clean(y: &J) -> J {
        match y {
            J::Int(_) => y.clone(),
            _ => J::Dbl(round10(y.num_d())),
        }
    }

    fn out_num(mode: &str, y: &J) -> J {
        if mode == "str" {
            return J::Str(fmt_num(&clean(y)));
        }
        if mode == "int" {
            let c = clean(y);
            if let J::Dbl(d) = &c {
                let d = *d;
                if d.is_finite() && d == d.trunc() && d.abs() < 1e15 {
                    return J::Int(d as i64);
                }
            }
            return c;
        }
        if mode == "float" {
            return J::Dbl(clean(y).num_d());
        }
        y.clone()
    }

    fn apply_op(op: &str, v: &J) -> J {
        match v {
            J::Str(s) if op != "id" => {
                let mut t: String = if op.starts_with("strip") {
                    strip(s).to_string()
                } else {
                    s.clone()
                };
                if op.ends_with("lower") {
                    t = t.to_lowercase();
                } else if op.ends_with("upper") {
                    t = t.to_uppercase();
                }
                J::Str(t)
            }
            _ => v.clone(),
        }
    }

    fn stringish(v: &J) -> String {
        match v {
            J::Null => String::new(),
            J::Bool(b) => (if *b { "true" } else { "false" }).to_string(),
            J::Int(i) => i.to_string(),
            J::Dbl(_) => fmt_num(v),
            J::Str(s) => s.clone(),
            _ => dumps(v),
        }
    }

    // -----------------------------------------------------------------------
    // Spec interpretation
    // -----------------------------------------------------------------------

    fn atom(a: &J, row: Option<&J>) -> bool {
        let col = a.get("col").s();
        let v: &J = match row {
            Some(r) => r.get(col),
            None => &NIL,
        };
        let op = a.get("op").s();
        let t = a.get("value");
        if a.get("num").truthy() {
            let xn = match to_num(v) {
                Some(x) => x,
                None => return false,
            };
            let x = xn.num_d();
            let tv = t.num_d();
            return match op {
                ">=" => x >= tv,
                "<=" => x <= tv,
                ">" => x > tv,
                "<" => x < tv,
                "==" => x == tv,
                _ => x != tv,
            };
        }
        let eq = same(v, t);
        if op == "==" {
            eq
        } else {
            !eq
        }
    }

    fn cond(a: &J, prev: Option<&J>, row: &J, nxt: Option<&J>) -> bool {
        let rel: &str = match a.find("rel") {
            Some(J::Str(s)) => s.as_str(),
            _ => return atom(a, Some(row)),
        };
        if rel == "next" {
            return atom(a.get("atom"), nxt);
        }
        if rel == "prev" {
            return atom(a.get("atom"), prev);
        }
        if rel == "has_prev" {
            return prev.is_some();
        }
        if rel == "has_next" {
            return nxt.is_some();
        }
        let nb = if rel.ends_with("prev") { prev } else { nxt };
        let eq = match nb {
            Some(n) => {
                let col = a.get("col").s();
                same(row.get(col), n.get(col))
            }
            None => false,
        };
        if rel.starts_with("eq") {
            eq
        } else {
            !eq
        }
    }

    fn keep_row(filter: &J, prev: Option<&J>, row: &J, nxt: Option<&J>) -> bool {
        let terms = filter.arr();
        if terms.is_empty() {
            return true;
        }
        for term in terms.iter() {
            if term.arr().iter().all(|a| cond(a, prev, row, nxt)) {
                return true;
            }
        }
        false
    }

    fn src_val(src: &J, row: &J) -> J {
        if src.find("one").is_some() {
            return J::Int(1);
        }
        if let Some(at) = src.find("atom") {
            return J::Int(if atom(at, Some(row)) { 1 } else { 0 });
        }
        match to_num(row.get(src.get("col").s())) {
            Some(x) => x,
            None => J::Int(0),
        }
    }

    fn is_stateful(f: &J) -> bool {
        let k = f.get("kind").s();
        k == "agg" || k == "counter" || k == "fsm"
    }

    fn init_state(f: &J) -> J {
        let kind = f.get("kind").s();
        let mut st = new_obj();
        if kind == "agg" {
            st.set("s", J::Int(0));
            st.set("n", J::Int(0));
            st.set("w", J::Arr(Vec::new()));
        } else if kind == "counter" {
            st.set("v", J::Null);
            st.set("p", J::Null);
            st.set("started", J::Bool(false));
        } else {
            st.set("v", f.get("init").clone());
        }
        st
    }

    fn step(f: &J, st: &mut J, row: &J) -> J {
        let kind = f.get("kind").s();
        if kind == "agg" {
            let x = src_val(f.get("src"), row);
            let w = f.get("window");
            let s: J;
            let n: i64;
            if let J::Null = w {
                let ns = add(st.get("s"), &x);
                let nn = st.get("n").as_int() + 1;
                st.set("s", ns.clone());
                st.set("n", J::Int(nn));
                s = ns;
                n = nn;
            } else {
                let wl = w.as_int();
                let mut win: Vec<J> = st.get("w").arr().to_vec();
                win.push(x);
                while (win.len() as i64) > wl {
                    win.remove(0);
                }
                let mut acc = J::Int(0);
                for v in win.iter() {
                    acc = add(&acc, v);
                }
                n = win.len() as i64;
                s = acc;
                st.set("w", J::Arr(win));
            }
            let s = if f.get("mean").truthy() {
                J::Dbl(s.num_d() / (n as f64))
            } else {
                s
            };
            return out_num(f.get("out").s(), &add(&mul(f.get("a"), &s), f.get("b")));
        }
        if kind == "counter" {
            let c = f.get("cond");
            let t = c.get("t").s();
            let started = st.get("started").truthy();
            let cur: J;
            let hit: bool;
            if t == "change" {
                cur = row.get(c.get("col").s()).clone();
                hit = started && !same(&cur, st.get("p"));
            } else {
                let cb = atom(c.get("atom"), Some(row));
                cur = J::Bool(cb);
                let p = st.get("p").truthy();
                hit = if t == "flip" {
                    started && cb != p
                } else if t == "rise" {
                    cb && !(started && p)
                } else {
                    cb
                };
            }
            let mut v = if started {
                st.get("v").clone()
            } else {
                f.get("start").clone()
            };
            if hit {
                v = add(&v, f.get("step"));
            }
            st.set("v", v.clone());
            st.set("p", cur);
            st.set("started", J::Bool(true));
            return out_num(f.get("out").s(), &v);
        }
        let mut newv: Option<J> = None;
        for r in f.get("rules").arr().iter() {
            let ra = r.arr();
            if ra.len() >= 2 && atom(&ra[0], Some(row)) {
                newv = Some(ra[1].clone());
                break;
            }
        }
        if let Some(v) = newv {
            st.set("v", v);
        }
        st.get("v").clone()
    }

    fn value(f: &J, row: &J) -> J {
        let kind = f.get("kind").s();
        if kind == "col" {
            return apply_op(f.get("op").s(), row.get(f.get("col").s()));
        }
        if kind == "const" {
            return f.get("value").clone();
        }
        if kind == "linear" {
            let x = row.get(f.get("col").s());
            let a = f.get("a");
            let b = f.get("b");
            if f.get("str").truthy() {
                return match to_num(x) {
                    Some(xn) => J::Str(fmt_num(&add(&mul(a, &xn), b))),
                    None => x.clone(),
                };
            }
            if !x.is_num() {
                return x.clone();
            }
            return add(&mul(a, x), b);
        }
        if kind == "affix" {
            let x = row.get(f.get("col").s());
            if let J::Null = x {
                return J::Null;
            }
            let s = apply_op(f.get("op").s(), &J::Str(stringish(x)));
            return J::Str(format!("{}{}{}", f.get("prefix").s(), s.s(), f.get("suffix").s()));
        }
        if kind == "split" {
            let x = row.get(f.get("col").s());
            if let J::Null = x {
                return J::Null;
            }
            let s = stringish(x);
            let sep = f.get("sep").s();
            let parts: Vec<String> = if sep.is_empty() {
                vec![s.clone()]
            } else {
                s.split(sep).map(|p| p.to_string()).collect()
            };
            let n = parts.len() as i64;
            let mut idx = f.get("index").as_int();
            if idx < 0 {
                idx += n;
            }
            if idx < 0 || idx >= n {
                return J::Str(String::new());
            }
            return J::Str(parts[idx as usize].clone());
        }
        if kind == "combine" {
            let cols = f.get("cols").arr();
            let c1 = if !cols.is_empty() { cols[0].s() } else { "" };
            let c2 = if cols.len() > 1 { cols[1].s() } else { "" };
            return J::Str(format!(
                "{}{}{}",
                stringish(row.get(c1)),
                f.get("sep").s(),
                stringish(row.get(c2))
            ));
        }
        J::Null
    }

    fn to_value(j: &J) -> Value {
        match j {
            J::Null => Value::Null,
            J::Bool(b) => Value::Bool(*b),
            J::Int(i) => Value::Int(*i),
            J::Dbl(d) => Value::Float(*d),
            J::Str(s) => Value::Str(s.clone()),
            _ => Value::Str(dumps(j)),
        }
    }

    const FNV_OFFSET: u64 = 0xcbf29ce484222325;

    fn fnv64(s: &[u8], seed: u64) -> u64 {
        let mut h = seed;
        for c in s.iter() {
            h ^= *c as u64;
            h = h.wrapping_mul(0x100000001b3);
        }
        h
    }

    fn hex64(h: u64) -> String {
        format!("{:016x}", h)
    }

    // -----------------------------------------------------------------------
    // Window columns: partitioned / segmented windows with bounded lookahead
    // -----------------------------------------------------------------------

    fn wcmp(x: &J, y: &J) -> std::cmp::Ordering {
        if x.is_num() && y.is_num() {
            let a = x.num_d();
            let b = y.num_d();
            return a.partial_cmp(&b).unwrap_or(std::cmp::Ordering::Equal);
        }
        let a = match x {
            J::Str(s) => s.clone(),
            _ => dumps(x),
        };
        let b = match y {
            J::Str(s) => s.clone(),
            _ => dumps(y),
        };
        a.cmp(&b)
    }

    fn wkey(f: &J, row: &J) -> String {
        let mut k: Vec<J> = Vec::new();
        for c in f.get("part").arr().iter() {
            k.push(row.get(c.s()).clone());
        }
        dumps(&J::Arr(k))
    }

    fn wreset(rs: &J, row: &J, prev: &J) -> bool {
        let t = rs.get("t").s();
        if t == "change" {
            let p = prev.arr();
            for (k, c) in rs.get("cols").arr().iter().enumerate() {
                let pv: &J = if k < p.len() { &p[k] } else { &NIL };
                if !same(row.get(c.s()), pv) {
                    return true;
                }
            }
            return false;
        }
        if t == "gap" {
            let x = match to_num(row.get(rs.get("col").s())) {
                Some(x) => x,
                None => return false,
            };
            let p = prev.arr();
            if p.is_empty() || !p[0].is_num() {
                return false;
            }
            let d = x.num_d() - p[0].num_d();
            let th = rs.get("th").num_d();
            return if rs.get("op").s() == ">" { d > th } else { d >= th };
        }
        for a in rs.get("atoms").arr().iter() {
            if atom(a, Some(row)) {
                return true;
            }
        }
        false
    }

    fn wprev(rs: &J, row: &J) -> J {
        if !matches!(rs, J::Obj(_)) {
            return J::Null;
        }
        let t = rs.get("t").s();
        if t == "change" {
            let v: Vec<J> = rs.get("cols").arr().iter().map(|c| row.get(c.s()).clone()).collect();
            return J::Arr(v);
        }
        if t == "gap" {
            return J::Arr(vec![to_num(row.get(rs.get("col").s())).unwrap_or(J::Null)]);
        }
        J::Null
    }

    fn wx(f: &J, row: &J) -> J {
        let op = f.get("op").s();
        let v = row.get(f.get("col").s());
        match to_num(v) {
            Some(x) => x,
            None => {
                if op == "rank" || op == "dense_rank" {
                    v.clone()
                } else {
                    J::Int(0)
                }
            }
        }
    }

    fn wagg(op: &str, mut xs: Vec<J>) -> J {
        if op == "median" {
            xs.sort_by(|a, b| wcmp(a, b));
            return xs[(xs.len() - 1) / 2].clone();
        }
        let mut t = J::Int(0);
        for v in xs.iter() {
            t = add(&t, v);
        }
        if op == "avg" {
            return J::Dbl(t.num_d() / (xs.len() as f64));
        }
        t
    }

    fn wresolve(f: &J, ps: &mut J, closed: bool, out: &mut Vec<(i64, J)>) {
        let op = f.get("op").s().to_string();
        let items: Vec<J> = ps.get("items").arr().to_vec();
        if op == "from_end" || op == "rank" || op == "dense_rank" {
            if !closed {
                return;
            }
            let n = ps.get("pos").as_int();
            if op == "from_end" {
                for it in items.iter() {
                    let a = it.arr();
                    out.push((a[0].as_int(), J::Int(n - a[2].as_int() + 1)));
                }
            } else {
                let desc = f.get("desc").truthy();
                let mut ds: Vec<J> = Vec::new();
                if op == "dense_rank" {
                    let mut s: Vec<J> = items.iter().map(|it| it.arr()[1].clone()).collect();
                    s.sort_by(|a, b| wcmp(a, b));
                    for x in s.into_iter() {
                        let dup = match ds.last() {
                            Some(l) => wcmp(l, &x) == std::cmp::Ordering::Equal,
                            None => false,
                        };
                        if !dup {
                            ds.push(x);
                        }
                    }
                    if desc {
                        ds.reverse();
                    }
                }
                for it in items.iter() {
                    let x = &it.arr()[1];
                    let mut r: i64 = 1;
                    if op == "rank" {
                        for o in items.iter() {
                            let c = wcmp(&o.arr()[1], x);
                            if (desc && c == std::cmp::Ordering::Greater)
                                || (!desc && c == std::cmp::Ordering::Less)
                            {
                                r += 1;
                            }
                        }
                    } else {
                        for (q, y) in ds.iter().enumerate() {
                            if wcmp(y, x) == std::cmp::Ordering::Equal {
                                r = q as i64 + 1;
                                break;
                            }
                        }
                    }
                    out.push((it.arr()[0].as_int(), J::Int(r)));
                }
            }
            ps.set("items", J::Arr(Vec::new()));
            ps.set("res", J::Int(0));
            return;
        }
        let lnone = matches!(f.get("L"), J::Null);
        let rnone = matches!(f.get("R"), J::Null);
        let l = f.get("L").as_int();
        let r = f.get("R").as_int();
        let mut j = ps.get("res").as_int();
        let sz = items.len() as i64;
        let dn0 = ps.get("dn").as_int();
        while j < sz {
            if !closed && (rnone || j + r >= sz) {
                break;
            }
            let lo = if lnone { 0 } else { std::cmp::max(0, j - l) };
            let hi = if rnone { sz } else { std::cmp::min(sz, j + r + 1) };
            let xs: Vec<J> = (lo..hi).map(|q| items[q as usize].arr()[1].clone()).collect();
            let val = if lnone && op != "median" && dn0 != 0 {
                let mut t = ps.get("ds").clone();
                for v in xs.iter() {
                    t = add(&t, v);
                }
                if op == "avg" {
                    J::Dbl(t.num_d() / ((dn0 + xs.len() as i64) as f64))
                } else {
                    t
                }
            } else {
                wagg(&op, xs)
            };
            out.push((items[j as usize].arr()[0].as_int(), val));
            j += 1;
        }
        if closed {
            ps.set("items", J::Arr(Vec::new()));
            ps.set("res", J::Int(0));
            ps.set("ds", J::Int(0));
            ps.set("dn", J::Int(0));
            return;
        }
        let drop: i64;
        if lnone {
            if op == "median" {
                drop = 0;
            } else {
                drop = j;
                let mut dsum = ps.get("ds").clone();
                let mut dn = dn0;
                for q in 0..drop {
                    dsum = add(&dsum, &items[q as usize].arr()[1]);
                    dn += 1;
                }
                ps.set("ds", dsum);
                ps.set("dn", J::Int(dn));
            }
        } else {
            drop = std::cmp::max(0, j - l);
        }
        if drop > 0 {
            ps.set("items", J::Arr(items[drop as usize..].to_vec()));
        }
        ps.set("res", J::Int(j - drop));
    }

    fn wfeed(f: &J, wst: &mut J, seq: i64, row: &J, out: &mut Vec<(i64, J)>) {
        let key = wkey(f, row);
        if wst.find("parts").is_none() {
            wst.set("parts", new_obj());
        }
        let rs = f.get("reset");
        let op = f.get("op").s();
        let parts = match wst.find_mut("parts") {
            Some(p) => p,
            None => return,
        };
        let fresh = parts.find(&key).is_none();
        if fresh {
            let mut p = new_obj();
            p.set("seg", J::Int(1));
            p.set("pos", J::Int(0));
            p.set("prev", J::Null);
            p.set("items", J::Arr(Vec::new()));
            p.set("res", J::Int(0));
            p.set("ds", J::Int(0));
            p.set("dn", J::Int(0));
            parts.set(&key, p);
        }
        let ps = match parts.find_mut(&key) {
            Some(p) => p,
            None => return,
        };
        if !fresh && matches!(rs, J::Obj(_)) && wreset(rs, row, ps.get("prev")) {
            wresolve(f, ps, true, out);
            let s = ps.get("seg").as_int() + 1;
            ps.set("seg", J::Int(s));
            ps.set("pos", J::Int(0));
        }
        let pos = ps.get("pos").as_int() + 1;
        ps.set("pos", J::Int(pos));
        ps.set("prev", wprev(rs, row));
        if op == "rn" {
            out.push((seq, J::Int(pos)));
            return;
        }
        if op == "seg" {
            let s = ps.get("seg").as_int();
            out.push((seq, J::Int(s)));
            return;
        }
        let x = if op == "from_end" { J::Int(0) } else { wx(f, row) };
        let mut items: Vec<J> = ps.get("items").arr().to_vec();
        items.push(J::Arr(vec![J::Int(seq), x, J::Int(pos)]));
        ps.set("items", J::Arr(items));
        wresolve(f, ps, false, out);
    }

    fn wfinal(f: &J, v: &J) -> J {
        out_num(f.get("out").s(), &add(&mul(f.get("a"), v), f.get("b")))
    }

    struct Spec {
        hash: String,
        format: String,
        filter: J,
        names: Vec<String>,
        fns: Vec<J>,
        stateful: Vec<bool>,
        kept: Vec<bool>,
        win: Vec<bool>,
    }

    impl Spec {
        fn new() -> Spec {
            let spec = parse_text(SPEC_TEXT).unwrap_or(J::Null);
            let bytes = SPEC_TEXT.as_bytes();
            let hash = format!(
                "{}{}",
                hex64(fnv64(bytes, FNV_OFFSET)),
                hex64(fnv64(bytes, 0x84222325cbf29ce4))
            );
            let mut names = Vec::new();
            let mut fns = Vec::new();
            let mut stateful = Vec::new();
            let mut kept = Vec::new();
            let mut win = Vec::new();
            for c in spec.get("columns").arr().iter() {
                let f = c.get("fn");
                names.push(c.get("name").s().to_string());
                stateful.push(is_stateful(f));
                kept.push(f.get("scope").s() == "kept");
                win.push(f.get("kind").s() == "win");
                fns.push(f.clone());
            }
            Spec {
                hash,
                format: spec.get("format").s().to_string(),
                filter: spec.get("filter").clone(),
                names,
                fns,
                stateful,
                kept,
                win,
            }
        }
    }

    // -----------------------------------------------------------------------
    // Streaming readers
    // -----------------------------------------------------------------------

    fn lossy(b: &[u8]) -> String {
        String::from_utf8_lossy(b).into_owned()
    }

    struct Reader {
        src: FileSrc,
        fmt: String,
        header: Option<Vec<String>>,
        json_started: bool,
        json_done: bool,
    }

    impl Reader {
        fn new(f: File, fmt: &str) -> Reader {
            let mut r = BufReader::new(f);
            let bom = match r.fill_buf() {
                Ok(b) => b.len() >= 3 && b[0] == 0xEF && b[1] == 0xBB && b[2] == 0xBF,
                Err(_) => false,
            };
            if bom {
                r.consume(3);
            }
            Reader {
                src: FileSrc { r },
                fmt: fmt.to_string(),
                header: None,
                json_started: false,
                json_done: false,
            }
        }

        // CSV (excel dialect) or TSV (QUOTE_NONE) record reader.
        fn record(&mut self) -> Option<Vec<String>> {
            let quoting = self.fmt == "csv";
            let delim = if quoting { b',' } else { b'\t' };
            let mut rec: Vec<String> = Vec::new();
            let mut cur: Vec<u8> = Vec::new();
            let mut any = false;
            let mut in_q = false;
            let mut start = true;
            loop {
                let c = match self.src.bump() {
                    Some(c) => c,
                    None => {
                        if !any {
                            return None;
                        }
                        rec.push(lossy(&cur));
                        return Some(rec);
                    }
                };
                if in_q {
                    if c == b'"' {
                        if self.src.peek() == Some(b'"') {
                            self.src.bump();
                            cur.push(b'"');
                        } else {
                            in_q = false;
                        }
                    } else {
                        cur.push(c);
                    }
                    continue;
                }
                if c == b'\n' || c == b'\r' {
                    if c == b'\r' && self.src.peek() == Some(b'\n') {
                        self.src.bump();
                    }
                    if !any {
                        continue;
                    }
                    rec.push(lossy(&cur));
                    return Some(rec);
                }
                any = true;
                if c == delim {
                    rec.push(lossy(&cur));
                    cur.clear();
                    start = true;
                    continue;
                }
                if quoting && c == b'"' && start {
                    in_q = true;
                    start = false;
                    continue;
                }
                cur.push(c);
                start = false;
            }
        }

        fn next_row(&mut self) -> Result<Option<J>, String> {
            if self.fmt == "csv" || self.fmt == "tsv" {
                loop {
                    let rec = match self.record() {
                        Some(r) => r,
                        None => return Ok(None),
                    };
                    if rec.is_empty() || (rec.len() == 1 && rec[0].is_empty()) {
                        continue;
                    }
                    if self.header.is_none() {
                        self.header = Some(rec);
                        continue;
                    }
                    let mut row = new_obj();
                    if let Some(header) = self.header.as_ref() {
                        for (k, h) in header.iter().enumerate() {
                            let v = if k < rec.len() { rec[k].clone() } else { String::new() };
                            row.set(h, J::Str(v));
                        }
                    }
                    return Ok(Some(row));
                }
            }
            if self.fmt == "jsonl" {
                loop {
                    let mut line: Vec<u8> = Vec::new();
                    let mut got = false;
                    loop {
                        match self.src.bump() {
                            None => break,
                            Some(b'\n') => {
                                got = true;
                                break;
                            }
                            Some(c) => {
                                got = true;
                                line.push(c);
                            }
                        }
                    }
                    if !got {
                        return Ok(None);
                    }
                    let text = lossy(&line);
                    let t = strip(&text);
                    if t.is_empty() {
                        continue;
                    }
                    let v = parse_text(t)?;
                    if let J::Obj(_) = v {
                        return Ok(Some(v));
                    }
                }
            }
            // json: top-level array of objects, parsed one element at a time
            if self.json_done {
                return Ok(None);
            }
            if !self.json_started {
                loop {
                    match self.src.bump() {
                        None => {
                            self.json_done = true;
                            return Ok(None);
                        }
                        Some(b'[') => break,
                        Some(_) => {}
                    }
                }
                self.json_started = true;
            }
            loop {
                ws(&mut self.src);
                match self.src.peek() {
                    None | Some(b']') => {
                        self.json_done = true;
                        return Ok(None);
                    }
                    Some(b',') => {
                        self.src.bump();
                    }
                    Some(_) => {
                        let v = parse_value(&mut self.src)?;
                        if let J::Obj(_) = v {
                            return Ok(Some(v));
                        }
                    }
                }
            }
        }
    }

    fn normalize(p: &Path) -> PathBuf {
        let mut out = PathBuf::new();
        for c in p.components() {
            match c {
                Component::CurDir => {}
                Component::ParentDir => {
                    out.pop();
                }
                other => out.push(other.as_os_str()),
            }
        }
        out
    }

    // -----------------------------------------------------------------------
    // Public API
    // -----------------------------------------------------------------------

    /// Streams rows of a data file through the inferred transformation.
    ///
    /// `buffer` bounds the number of input rows held in memory (rows are
    /// processed one at a time with a single row of lookahead).  When a
    /// `cache_dir` is given the full stream state is persisted after every
    /// emitted row, so a later process resumes exactly where this one stopped.
    pub struct DynamicPreprocessor {
        buffer: usize,
        cache_dir: Option<String>,
        spec: Spec,
        reader: Option<Reader>,
        active: bool,
        finished: bool,
        skip: i64,
        idx: i64,
        pos: i64,
        prev: Option<J>,
        pend: Option<(J, J)>,
        cols: Vec<J>,
        wq: std::collections::VecDeque<J>,
        wbase: i64,
        eof_seen: bool,
        state_file: Option<PathBuf>,
        sig: J,
    }

    impl DynamicPreprocessor {
        pub fn new(buffer: usize, cache_dir: Option<&str>) -> DynamicPreprocessor {
            let cache = match cache_dir {
                Some(c) if !c.is_empty() => Some(c.to_string()),
                _ => None,
            };
            let mut pre = DynamicPreprocessor {
                buffer: if buffer < 1 { 1 } else { buffer },
                cache_dir: cache,
                spec: Spec::new(),
                reader: None,
                active: false,
                finished: false,
                skip: 0,
                idx: 0,
                pos: 0,
                prev: None,
                pend: None,
                cols: Vec::new(),
                wq: std::collections::VecDeque::new(),
                wbase: 0,
                eof_seen: false,
                state_file: None,
                sig: J::Null,
            };
            pre.fresh();
            pre
        }

        fn fresh(&mut self) {
            self.pos = 0;
            self.prev = None;
            self.pend = None;
            let mut cols = Vec::new();
            for k in 0..self.spec.fns.len() {
                if self.spec.stateful[k] {
                    cols.push(init_state(&self.spec.fns[k]));
                } else if self.spec.win[k] {
                    let mut o = new_obj();
                    o.set("parts", new_obj());
                    cols.push(o);
                } else {
                    cols.push(J::Null);
                }
            }
            self.cols = cols;
            self.wq.clear();
            self.wbase = 0;
        }

        fn stream_json(&self) -> J {
            let mut st = new_obj();
            st.set("pos", J::Int(self.pos));
            st.set(
                "prev",
                match &self.prev {
                    Some(p) => p.clone(),
                    None => J::Null,
                },
            );
            st.set(
                "pend",
                match &self.pend {
                    Some(p) => J::Arr(vec![p.0.clone(), p.1.clone()]),
                    None => J::Null,
                },
            );
            let mut c = new_obj();
            for k in 0..self.spec.fns.len() {
                if self.spec.stateful[k] || self.spec.win[k] {
                    c.set(&k.to_string(), self.cols[k].clone());
                }
            }
            st.set("cols", c);
            st.set("wq", J::Arr(self.wq.iter().cloned().collect()));
            st.set("wbase", J::Int(self.wbase));
            st
        }

        fn load_stream(&mut self, st: &J) -> bool {
            let pos = match st.get("pos") {
                J::Int(i) => *i,
                _ => return false,
            };
            self.fresh();
            self.pos = pos;
            let pr = st.get("prev");
            self.prev = if let J::Obj(_) = pr { Some(pr.clone()) } else { None };
            let pe = st.get("pend").arr();
            self.pend = if pe.len() == 2 {
                Some((pe[0].clone(), pe[1].clone()))
            } else {
                None
            };
            let cols = st.get("cols");
            for k in 0..self.spec.fns.len() {
                if !self.spec.stateful[k] && !self.spec.win[k] {
                    continue;
                }
                let ok = match cols.find(&k.to_string()) {
                    Some(v) => {
                        if let J::Obj(_) = v {
                            self.cols[k] = v.clone();
                            true
                        } else {
                            false
                        }
                    }
                    None => false,
                };
                if !ok {
                    self.fresh();
                    return false;
                }
            }
            for e in st.get("wq").arr().iter() {
                self.wq.push_back(e.clone());
            }
            if let J::Int(b) = st.get("wbase") {
                self.wbase = *b;
            }
            true
        }

        fn save(&self, done: bool) {
            let file = match &self.state_file {
                Some(f) => f.clone(),
                None => return,
            };
            let mut data = new_obj();
            data.set("sig", self.sig.clone());
            data.set("stream", self.stream_json());
            data.set("done", J::Bool(done));
            let mut tmp = file.clone().into_os_string();
            tmp.push(".tmp");
            let tmp = PathBuf::from(tmp);
            let written = match File::create(&tmp) {
                Ok(mut fh) => fh.write_all(dumps(&data).as_bytes()).is_ok(),
                Err(_) => false,
            };
            if written {
                let _ = fs::rename(&tmp, &file);
            }
        }

        // Open a data file (same format/schema as the sample input).
        // Resets internal stream/state to the start of this file (or to the
        // cached position when a cache_dir is configured).
        pub fn open<P: AsRef<std::path::Path>>(&mut self, path: P) -> std::io::Result<()> {
            let p = path.as_ref();
            let abs = if p.is_absolute() {
                p.to_path_buf()
            } else {
                std::env::current_dir()?.join(p)
            };
            let abs = normalize(&abs);
            let file = File::open(&abs)?;
            self.reader = Some(Reader::new(file, &self.spec.format));
            self.fresh();
            self.state_file = None;
            self.active = false;
            if let Some(cd) = self.cache_dir.clone() {
                let pstr = abs.to_string_lossy().into_owned();
                let md = fs::metadata(&abs)?;
                let size = md.len() as i64;
                let mns: i64 = match md.modified() {
                    Ok(t) => match t.duration_since(std::time::UNIX_EPOCH) {
                        Ok(d) => d.as_nanos() as i64,
                        Err(_) => 0,
                    },
                    Err(_) => 0,
                };
                let mut sig = new_obj();
                sig.set("path", J::Str(pstr.clone()));
                sig.set("size", J::Int(size));
                sig.set("mtime_ns", J::Int(mns));
                sig.set("spec", J::Str(self.spec.hash.clone()));
                let key_src = format!("{}\u{0}{}", self.spec.hash, pstr);
                let key = hex64(fnv64(key_src.as_bytes(), FNV_OFFSET));
                let dir = Path::new(&cd).join(key);
                fs::create_dir_all(&dir)?;
                let sf = dir.join("state.json");
                if let Ok(bytes) = fs::read(&sf) {
                    let text = lossy(&bytes);
                    if let Ok(prev) = parse_text(&text) {
                        if dumps(prev.get("sig")) == dumps(&sig) && !prev.get("done").truthy() {
                            if !self.load_stream(prev.get("stream")) {
                                self.fresh();
                            }
                        }
                    }
                }
                self.sig = sig;
                self.state_file = Some(sf);
                self.save(false);
            }
            self.skip = self.pos;
            self.idx = 0;
            self.eof_seen = false;
            self.active = true;
            self.finished = false;
            Ok(())
        }

        fn read_vals(&mut self, row: &J) -> J {
            let mut vals = new_obj();
            for k in 0..self.spec.fns.len() {
                if self.spec.stateful[k] && !self.spec.kept[k] {
                    let v = step(&self.spec.fns[k], &mut self.cols[k], row);
                    vals.set(&k.to_string(), v);
                }
            }
            vals
        }

        fn decide(&mut self, row: J, vals: J, nxt: Option<&J>) -> Option<Row> {
            let keep = keep_row(&self.spec.filter, self.prev.as_ref(), &row, nxt);
            if !keep {
                self.prev = Some(row);
                return None;
            }
            let mut out: Row = BTreeMap::new();
            for k in 0..self.spec.fns.len() {
                let v = if self.spec.win[k] {
                    vals.get(&k.to_string()).clone()
                } else if self.spec.stateful[k] {
                    if self.spec.kept[k] {
                        step(&self.spec.fns[k], &mut self.cols[k], &row)
                    } else {
                        vals.get(&k.to_string()).clone()
                    }
                } else {
                    value(&self.spec.fns[k], &row)
                };
                out.insert(self.spec.names[k].clone(), to_value(&v));
            }
            self.prev = Some(row);
            Some(out)
        }

        fn apply_emits(&mut self, k: usize, out: Vec<(i64, J)>) {
            for (seq, v) in out.into_iter() {
                let fv = wfinal(&self.spec.fns[k], &v);
                let idx = (seq - self.wbase) as usize;
                if let Some(J::Arr(a)) = self.wq.get_mut(idx) {
                    if a.len() == 3 {
                        a[1].set(&k.to_string(), fv);
                        let n = a[2].as_int();
                        a[2] = J::Int(n - 1);
                    }
                }
            }
        }

        fn win_push(&mut self, row: &J) {
            let seq = self.wbase + self.wq.len() as i64;
            let need = self.spec.win.iter().filter(|w| **w).count() as i64;
            self.wq.push_back(J::Arr(vec![row.clone(), new_obj(), J::Int(need)]));
            for k in 0..self.spec.fns.len() {
                if !self.spec.win[k] {
                    continue;
                }
                let mut out: Vec<(i64, J)> = Vec::new();
                wfeed(&self.spec.fns[k], &mut self.cols[k], seq, row, &mut out);
                self.apply_emits(k, out);
            }
        }

        fn win_close(&mut self) {
            for k in 0..self.spec.fns.len() {
                if !self.spec.win[k] {
                    continue;
                }
                let mut out: Vec<(i64, J)> = Vec::new();
                if let Some(J::Obj(items)) = self.cols[k].find_mut("parts") {
                    for item in items.iter_mut() {
                        wresolve(&self.spec.fns[k], &mut item.1, true, &mut out);
                    }
                }
                self.apply_emits(k, out);
            }
        }

        // Move one fully resolved row from the window queue through the
        // filter stage; None when the queue front is not ready yet.
        fn pop_ready(&mut self) -> Option<Option<Row>> {
            let ready = match self.wq.front() {
                Some(J::Arr(a)) => a.len() == 3 && a[2].as_int() <= 0,
                _ => false,
            };
            if !ready {
                return None;
            }
            let e = match self.wq.pop_front() {
                Some(e) => e,
                None => return None,
            };
            self.wbase += 1;
            let mut parts = match e {
                J::Arr(a) => a,
                _ => return None,
            };
            let wv = parts.remove(1);
            let row = parts.remove(0);
            let mut vals = self.read_vals(&row);
            if let J::Obj(items) = wv {
                for (kk, v) in items.into_iter() {
                    vals.set(&kk, v);
                }
            }
            let got = match self.pend.take() {
                Some((prow, pvals)) => self.decide(prow, pvals, Some(&row)),
                None => None,
            };
            self.pend = Some((row, vals));
            Some(got)
        }

        fn advance(&mut self) -> Option<Row> {
            if !self.active || self.finished {
                return None;
            }
            loop {
                if let Some(got) = self.pop_ready() {
                    if got.is_some() {
                        self.save(false);
                        return got;
                    }
                    continue;
                }
                if self.eof_seen {
                    break;
                }
                let r = match self.reader.as_mut() {
                    Some(rd) => rd.next_row(),
                    None => return None,
                };
                let row = match r {
                    Ok(Some(row)) => row,
                    Ok(None) => {
                        self.eof_seen = true;
                        self.win_close();
                        continue;
                    }
                    Err(_) => {
                        self.finished = true;
                        return None;
                    }
                };
                self.idx += 1;
                if self.idx <= self.skip {
                    continue;
                }
                self.win_push(&row);
                self.pos = self.idx;
            }
            if let Some((prow, pvals)) = self.pend.take() {
                if let Some(out) = self.decide(prow, pvals, None) {
                    self.save(false);
                    return Some(out);
                }
            }
            self.finished = true;
            self.save(true);
            None
        }
    }

    impl Iterator for DynamicPreprocessor {
        type Item = Row;

        fn next(&mut self) -> Option<Row> {
            self.advance()
        }
    }
}
