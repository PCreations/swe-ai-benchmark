#include "dynamic_preprocessor.h"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <filesystem>
#include <fstream>
#include <functional>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace @MODULE@ {

namespace {

namespace fs = std::filesystem;

// ---------------------------------------------------------------------------
// Internal JSON-like value (spec, rows, persisted state)
// ---------------------------------------------------------------------------

struct J {
    enum Kind { Null, Bool, Int, Dbl, Str, Arr, Obj };
    Kind k = Null;
    bool b = false;
    long long i = 0;
    double d = 0.0;
    std::string s;
    std::vector<J> a;               // array items, or object values
    std::vector<std::string> keys;  // object keys (parallel to a)

    static J null() { return J(); }
    static J boolean(bool v) { J j; j.k = Bool; j.b = v; return j; }
    static J integer(long long v) { J j; j.k = Int; j.i = v; return j; }
    static J dbl(double v) { J j; j.k = Dbl; j.d = v; return j; }
    static J str(const std::string& v) { J j; j.k = Str; j.s = v; return j; }
    static J arr() { J j; j.k = Arr; return j; }
    static J obj() { J j; j.k = Obj; return j; }

    const J* find(const std::string& key) const {
        if (k != Obj) return nullptr;
        for (std::size_t n = 0; n < keys.size(); ++n)
            if (keys[n] == key) return &a[n];
        return nullptr;
    }
    J* find(const std::string& key) {
        if (k != Obj) return nullptr;
        for (std::size_t n = 0; n < keys.size(); ++n)
            if (keys[n] == key) return &a[n];
        return nullptr;
    }
    const J& get(const std::string& key) const {
        static const J nil;
        const J* p = find(key);
        return p ? *p : nil;
    }
    void set(const std::string& key, const J& v) {
        J* p = find(key);
        if (p) { *p = v; return; }
        keys.push_back(key);
        a.push_back(v);
    }
};

bool is_num(const J& v) { return v.k == J::Int || v.k == J::Dbl; }
double num_d(const J& v) { return v.k == J::Int ? (double)v.i : (v.k == J::Dbl ? v.d : 0.0); }
bool truthy(const J& v) {
    switch (v.k) {
        case J::Null: return false;
        case J::Bool: return v.b;
        case J::Int: return v.i != 0;
        case J::Dbl: return v.d != 0.0;
        case J::Str: return !v.s.empty();
        default: return !v.a.empty();
    }
}
const std::string& sval(const J& v) { static const std::string e; return v.k == J::Str ? v.s : e; }

J add(const J& x, const J& y) {
    if (x.k == J::Int && y.k == J::Int) return J::integer((long long)((unsigned long long)x.i + (unsigned long long)y.i));
    return J::dbl(num_d(x) + num_d(y));
}
J mul(const J& x, const J& y) {
    if (x.k == J::Int && y.k == J::Int) return J::integer((long long)((unsigned long long)x.i * (unsigned long long)y.i));
    return J::dbl(num_d(x) * num_d(y));
}

// ---------------------------------------------------------------------------
// JSON parsing / serialisation
// ---------------------------------------------------------------------------

struct Src {
    std::istream& in;
    explicit Src(std::istream& s) : in(s) {}
    int peek() { return in.peek(); }
    int get() { return in.get(); }
    void ws() {
        int c;
        while ((c = peek()) == ' ' || c == '\t' || c == '\n' || c == '\r') get();
    }
};

[[noreturn]] void fail(const char* msg) { throw std::runtime_error(std::string("dynamic_preprocessor: ") + msg); }

void put_utf8(std::string& o, uint32_t cp) {
    if (cp < 0x80) o += (char)cp;
    else if (cp < 0x800) { o += (char)(0xC0 | (cp >> 6)); o += (char)(0x80 | (cp & 0x3F)); }
    else if (cp < 0x10000) {
        o += (char)(0xE0 | (cp >> 12)); o += (char)(0x80 | ((cp >> 6) & 0x3F)); o += (char)(0x80 | (cp & 0x3F));
    } else {
        o += (char)(0xF0 | (cp >> 18)); o += (char)(0x80 | ((cp >> 12) & 0x3F));
        o += (char)(0x80 | ((cp >> 6) & 0x3F)); o += (char)(0x80 | (cp & 0x3F));
    }
}

uint32_t hex4(Src& s) {
    uint32_t v = 0;
    for (int n = 0; n < 4; ++n) {
        int c = s.get();
        v <<= 4;
        if (c >= '0' && c <= '9') v |= (uint32_t)(c - '0');
        else if (c >= 'a' && c <= 'f') v |= (uint32_t)(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') v |= (uint32_t)(c - 'A' + 10);
        else fail("bad \\u escape");
    }
    return v;
}

std::string parse_string(Src& s) {
    if (s.get() != '"') fail("expected string");
    std::string o;
    for (;;) {
        int c = s.get();
        if (c == EOF) fail("unterminated string");
        if (c == '"') break;
        if (c != '\\') { o += (char)c; continue; }
        c = s.get();
        switch (c) {
            case '"': o += '"'; break;
            case '\\': o += '\\'; break;
            case '/': o += '/'; break;
            case 'b': o += '\b'; break;
            case 'f': o += '\f'; break;
            case 'n': o += '\n'; break;
            case 'r': o += '\r'; break;
            case 't': o += '\t'; break;
            case 'u': {
                uint32_t cp = hex4(s);
                if (cp >= 0xD800 && cp < 0xDC00 && s.peek() == '\\') {
                    s.get();
                    if (s.get() != 'u') fail("bad surrogate");
                    uint32_t lo = hex4(s);
                    if (lo >= 0xDC00 && lo < 0xE000) cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                    else { put_utf8(o, cp); cp = lo; }
                }
                put_utf8(o, cp);
                break;
            }
            default: fail("bad escape");
        }
    }
    return o;
}

J parse_value(Src& s) {
    s.ws();
    int c = s.peek();
    if (c == '{') {
        s.get();
        J o = J::obj();
        s.ws();
        if (s.peek() == '}') { s.get(); return o; }
        for (;;) {
            s.ws();
            std::string key = parse_string(s);
            s.ws();
            if (s.get() != ':') fail("expected ':'");
            J v = parse_value(s);
            o.set(key, v);
            s.ws();
            int d = s.get();
            if (d == ',') continue;
            if (d == '}') break;
            fail("expected ',' or '}'");
        }
        return o;
    }
    if (c == '[') {
        s.get();
        J o = J::arr();
        s.ws();
        if (s.peek() == ']') { s.get(); return o; }
        for (;;) {
            o.a.push_back(parse_value(s));
            s.ws();
            int d = s.get();
            if (d == ',') continue;
            if (d == ']') break;
            fail("expected ',' or ']'");
        }
        return o;
    }
    if (c == '"') return J::str(parse_string(s));
    if (c == 't' || c == 'f' || c == 'n' || c == 'N' || c == 'I') {
        std::string w;
        while (std::isalpha(s.peek())) w += (char)s.get();
        if (w == "true") return J::boolean(true);
        if (w == "false") return J::boolean(false);
        if (w == "null") return J::null();
        if (w == "NaN") return J::dbl(NAN);
        if (w == "Infinity") return J::dbl(INFINITY);
        fail("bad literal");
    }
    std::string t;
    bool flt = false;
    while (true) {
        int d = s.peek();
        if ((d >= '0' && d <= '9') || d == '-' || d == '+') t += (char)s.get();
        else if (d == '.' || d == 'e' || d == 'E') { flt = true; t += (char)s.get(); }
        else if (d == 'I' && t == "-") {
            std::string w;
            while (std::isalpha(s.peek())) w += (char)s.get();
            if (w == "Infinity") return J::dbl(-INFINITY);
            fail("bad literal");
        } else break;
    }
    if (t.empty()) fail("unexpected character");
    if (!flt) {
        errno = 0;
        char* end = nullptr;
        long long v = std::strtoll(t.c_str(), &end, 10);
        if (errno == 0 && end && *end == 0) return J::integer(v);
    }
    return J::dbl(std::strtod(t.c_str(), nullptr));
}

J parse_text(const std::string& text) {
    std::istringstream is(text);
    Src s(is);
    return parse_value(s);
}

void esc_json(const std::string& v, std::string& o) {
    o += '"';
    for (unsigned char c : v) {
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

void dump(const J& v, std::string& o) {
    switch (v.k) {
        case J::Null: o += "null"; break;
        case J::Bool: o += v.b ? "true" : "false"; break;
        case J::Int: o += std::to_string(v.i); break;
        case J::Dbl: {
            if (!std::isfinite(v.d)) { o += "null"; break; }
            char b[64];
            std::snprintf(b, sizeof b, "%.17g", v.d);
            std::string t(b);
            if (t.find_first_of(".eE") == std::string::npos) t += ".0";
            o += t;
            break;
        }
        case J::Str: esc_json(v.s, o); break;
        case J::Arr: {
            o += '[';
            for (std::size_t n = 0; n < v.a.size(); ++n) { if (n) o += ','; dump(v.a[n], o); }
            o += ']';
            break;
        }
        case J::Obj: {
            std::vector<std::size_t> idx(v.keys.size());
            for (std::size_t n = 0; n < idx.size(); ++n) idx[n] = n;
            std::sort(idx.begin(), idx.end(), [&](std::size_t x, std::size_t y) { return v.keys[x] < v.keys[y]; });
            o += '{';
            bool first = true;
            for (std::size_t n : idx) {
                if (!first) o += ',';
                first = false;
                esc_json(v.keys[n], o);
                o += ':';
                dump(v.a[n], o);
            }
            o += '}';
            break;
        }
    }
}

std::string dumps(const J& v) { std::string o; dump(v, o); return o; }

// ---------------------------------------------------------------------------
// Unicode helpers (strip / lower / upper)
// ---------------------------------------------------------------------------

std::vector<uint32_t> decode(const std::string& s) {
    std::vector<uint32_t> r;
    std::size_t n = 0, len = s.size();
    while (n < len) {
        unsigned char c = (unsigned char)s[n];
        int extra = c < 0x80 ? 0 : (c >> 5) == 6 ? 1 : (c >> 4) == 14 ? 2 : (c >> 3) == 30 ? 3 : -1;
        if (extra <= 0 || n + (std::size_t)extra >= len) { r.push_back(c); ++n; continue; }
        uint32_t cp = c & (0x3F >> extra);
        bool ok = true;
        for (int m = 1; m <= extra; ++m) {
            unsigned char cc = (unsigned char)s[n + (std::size_t)m];
            if ((cc & 0xC0) != 0x80) { ok = false; break; }
            cp = (cp << 6) | (cc & 0x3F);
        }
        if (!ok) { r.push_back(c); ++n; continue; }
        r.push_back(cp);
        n += (std::size_t)extra + 1;
    }
    return r;
}

std::string encode(const std::vector<uint32_t>& cps) {
    std::string o;
    for (uint32_t cp : cps) put_utf8(o, cp);
    return o;
}

bool is_space(uint32_t c) {
    return (c >= 9 && c <= 13) || (c >= 0x1C && c <= 0x20) || c == 0x85 || c == 0xA0 || c == 0x1680 ||
           (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 || c == 0x202F || c == 0x205F || c == 0x3000;
}

std::string strip(const std::string& s) {
    std::vector<uint32_t> c = decode(s);
    std::size_t lo = 0, hi = c.size();
    while (lo < hi && is_space(c[lo])) ++lo;
    while (hi > lo && is_space(c[hi - 1])) --hi;
    return encode(std::vector<uint32_t>(c.begin() + (long)lo, c.begin() + (long)hi));
}

void lower_cp(uint32_t c, std::vector<uint32_t>& o) {
    if (c >= 'A' && c <= 'Z') c += 32;
    else if (c >= 0xC0 && c <= 0xDE && c != 0xD7) c += 32;
    else if (c == 0x130) { o.push_back('i'); o.push_back(0x307); return; }
    else if (c >= 0x100 && c <= 0x137 && c % 2 == 0) c += 1;
    else if (c >= 0x139 && c <= 0x148 && c % 2 == 1) c += 1;
    else if (c >= 0x14A && c <= 0x177 && c % 2 == 0) c += 1;
    else if (c == 0x178) c = 0xFF;
    else if (c >= 0x179 && c <= 0x17E && c % 2 == 1) c += 1;
    else if (c >= 0x391 && c <= 0x3A9 && c != 0x3A2) c += 32;
    else if (c == 0x386) c = 0x3AC;
    else if (c >= 0x388 && c <= 0x38A) c += 37;
    else if (c == 0x38C) c = 0x3CC;
    else if (c == 0x38E || c == 0x38F) c += 63;
    else if (c >= 0x410 && c <= 0x42F) c += 32;
    else if (c >= 0x400 && c <= 0x40F) c += 80;
    else if (c >= 0x460 && c <= 0x481 && c % 2 == 0) c += 1;
    else if (c >= 0x48A && c <= 0x4BF && c % 2 == 0) c += 1;
    else if (c >= 0xFF21 && c <= 0xFF3A) c += 32;
    o.push_back(c);
}

void upper_cp(uint32_t c, std::vector<uint32_t>& o) {
    if (c >= 'a' && c <= 'z') c -= 32;
    else if (c == 0xDF) { o.push_back('S'); o.push_back('S'); return; }
    else if (c >= 0xE0 && c <= 0xFE && c != 0xF7) c -= 32;
    else if (c == 0xFF) c = 0x178;
    else if (c == 0xB5) c = 0x39C;
    else if (c == 0x131) c = 'I';
    else if (c == 0x17F) c = 'S';
    else if (c >= 0x101 && c <= 0x137 && c % 2 == 1) c -= 1;
    else if (c >= 0x13A && c <= 0x148 && c % 2 == 0) c -= 1;
    else if (c >= 0x14B && c <= 0x177 && c % 2 == 1) c -= 1;
    else if (c >= 0x17A && c <= 0x17E && c % 2 == 0) c -= 1;
    else if (c == 0x3C2) c = 0x3A3;
    else if (c >= 0x3B1 && c <= 0x3C9) c -= 32;
    else if (c == 0x3AC) c = 0x386;
    else if (c >= 0x3AD && c <= 0x3AF) c -= 37;
    else if (c == 0x3CC) c = 0x38C;
    else if (c == 0x3CD || c == 0x3CE) c -= 63;
    else if (c >= 0x430 && c <= 0x44F) c -= 32;
    else if (c >= 0x450 && c <= 0x45F) c -= 80;
    else if (c >= 0x461 && c <= 0x481 && c % 2 == 1) c -= 1;
    else if (c >= 0x48B && c <= 0x4BF && c % 2 == 1) c -= 1;
    else if (c >= 0xFF41 && c <= 0xFF5A) c -= 32;
    o.push_back(c);
}

std::string lower(const std::string& s) {
    std::vector<uint32_t> o;
    for (uint32_t c : decode(s)) lower_cp(c, o);
    return encode(o);
}

std::string upper(const std::string& s) {
    std::vector<uint32_t> o;
    for (uint32_t c : decode(s)) upper_cp(c, o);
    return encode(o);
}

// ---------------------------------------------------------------------------
// Python-compatible numeric helpers
// ---------------------------------------------------------------------------

bool match_num(const std::string& s) {
    std::size_t n = 0, len = s.size();
    auto dig = [&](std::size_t p) { return p < len && s[p] >= '0' && s[p] <= '9'; };
    if (n < len && (s[n] == '+' || s[n] == '-')) ++n;
    if (dig(n)) {
        while (dig(n)) ++n;
        if (n < len && s[n] == '.') { ++n; while (dig(n)) ++n; }
    } else if (n < len && s[n] == '.') {
        ++n;
        if (!dig(n)) return false;
        while (dig(n)) ++n;
    } else {
        return false;
    }
    if (n < len && (s[n] == 'e' || s[n] == 'E')) {
        ++n;
        if (n < len && (s[n] == '+' || s[n] == '-')) ++n;
        if (!dig(n)) return false;
        while (dig(n)) ++n;
    }
    return n == len;
}

// Returns false when the value has no numeric reading.
bool to_num(const J& v, J& out) {
    if (v.k == J::Int || v.k == J::Dbl) { out = v; return true; }
    if (v.k == J::Str) {
        std::string t = strip(v.s);
        if (match_num(t)) { out = J::dbl(std::strtod(t.c_str(), nullptr)); return true; }
    }
    return false;
}

bool same(const J& x, const J& y) {
    if (x.k == J::Bool || y.k == J::Bool) return x.k == y.k && x.b == y.b;
    if (x.k == J::Null || y.k == J::Null) return x.k == y.k;
    if (is_num(x) && is_num(y)) {
        if (x.k == J::Int && y.k == J::Int) return x.i == y.i;
        return num_d(x) == num_d(y);
    }
    if (x.k != y.k) return false;
    if (x.k == J::Str) return x.s == y.s;
    return dumps(x) == dumps(y);
}

std::string py_repr(double y) {
    if (std::isnan(y)) return "nan";
    if (std::isinf(y)) return y > 0 ? "inf" : "-inf";
    if (y == 0) return std::signbit(y) ? "-0.0" : "0.0";
    char b[64];
    int p = 1;
    for (; p <= 17; ++p) {
        std::snprintf(b, sizeof b, "%.*e", p - 1, y);
        if (std::strtod(b, nullptr) == y) break;
    }
    std::string t(b);
    bool neg = false;
    if (t[0] == '-') { neg = true; t = t.substr(1); }
    std::size_t e = t.find('e');
    int exp10 = std::atoi(t.c_str() + e + 1);
    std::string digits;
    for (std::size_t n = 0; n < e; ++n) if (t[n] != '.') digits += t[n];
    while (digits.size() > 1 && digits.back() == '0') digits.pop_back();
    int decpt = exp10 + 1;
    std::string o;
    if (decpt <= -4 || decpt > 16) {
        o = digits.substr(0, 1);
        if (digits.size() > 1) o += "." + digits.substr(1);
        char eb[16];
        std::snprintf(eb, sizeof eb, "e%c%02d", exp10 < 0 ? '-' : '+', std::abs(exp10));
        o += eb;
    } else if (decpt <= 0) {
        o = "0." + std::string((std::size_t)(-decpt), '0') + digits;
    } else if ((std::size_t)decpt >= digits.size()) {
        o = digits + std::string((std::size_t)decpt - digits.size(), '0') + ".0";
    } else {
        o = digits.substr(0, (std::size_t)decpt) + "." + digits.substr((std::size_t)decpt);
    }
    return neg ? "-" + o : o;
}

std::string fmt_num(const J& y) {
    if (y.k == J::Int) return std::to_string(y.i);
    double d = num_d(y);
    if (std::isfinite(d) && d == std::trunc(d) && std::fabs(d) < 1e16) return std::to_string((long long)d);
    return py_repr(d);
}

double round10(double y) {
    if (!std::isfinite(y)) return y;
    std::vector<char> b(512);
    int n = std::snprintf(b.data(), b.size(), "%.10f", y);
    if (n < 0 || (std::size_t)n >= b.size()) return y;
    return std::strtod(b.data(), nullptr);
}

J clean(const J& y) { return y.k == J::Int ? y : J::dbl(round10(num_d(y))); }

J out_num(const std::string& mode, const J& y) {
    if (mode == "str") return J::str(fmt_num(clean(y)));
    if (mode == "int") {
        J c = clean(y);
        if (c.k == J::Dbl && std::isfinite(c.d) && c.d == std::trunc(c.d) && std::fabs(c.d) < 1e15)
            return J::integer((long long)c.d);
        return c;
    }
    if (mode == "float") return J::dbl(num_d(clean(y)));
    return y;
}

J apply_op(const std::string& op, const J& v) {
    if (v.k != J::Str || op == "id") return v;
    std::string s = v.s;
    if (op.rfind("strip", 0) == 0) s = strip(s);
    std::size_t L = op.size();
    if (L >= 5 && op.compare(L - 5, 5, "lower") == 0) s = lower(s);
    else if (L >= 5 && op.compare(L - 5, 5, "upper") == 0) s = upper(s);
    return J::str(s);
}

std::string stringish(const J& v) {
    switch (v.k) {
        case J::Null: return "";
        case J::Bool: return v.b ? "true" : "false";
        case J::Int: return std::to_string(v.i);
        case J::Dbl: return fmt_num(v);
        case J::Str: return v.s;
        default: return dumps(v);
    }
}

// ---------------------------------------------------------------------------
// Spec interpretation
// ---------------------------------------------------------------------------

const J& rget(const J* row, const std::string& col) {
    static const J nil;
    if (!row) return nil;
    return row->get(col);
}

bool atom(const J& a, const J* row) {
    const J& v = rget(row, sval(a.get("col")));
    const std::string& op = sval(a.get("op"));
    const J& t = a.get("value");
    if (truthy(a.get("num"))) {
        J xn;
        if (!to_num(v, xn)) return false;
        double x = num_d(xn), tv = num_d(t);
        if (op == ">=") return x >= tv;
        if (op == "<=") return x <= tv;
        if (op == ">") return x > tv;
        if (op == "<") return x < tv;
        if (op == "==") return x == tv;
        return x != tv;
    }
    bool eq = same(v, t);
    return op == "==" ? eq : !eq;
}

bool cond(const J& a, const J* prev, const J& row, const J* nxt) {
    const J* relp = a.find("rel");
    if (!relp || relp->k != J::Str) return atom(a, &row);
    const std::string& rel = relp->s;
    if (rel == "next") return atom(a.get("atom"), nxt);
    if (rel == "prev") return atom(a.get("atom"), prev);
    if (rel == "has_prev") return prev != nullptr;
    if (rel == "has_next") return nxt != nullptr;
    bool use_prev = rel.size() >= 4 && rel.compare(rel.size() - 4, 4, "prev") == 0;
    const J* nb = use_prev ? prev : nxt;
    bool eq = false;
    if (nb) {
        const std::string& col = sval(a.get("col"));
        eq = same(row.get(col), nb->get(col));
    }
    return rel.rfind("eq", 0) == 0 ? eq : !eq;
}

J src_val(const J& src, const J& row) {
    if (src.find("one")) return J::integer(1);
    if (const J* at = src.find("atom")) return J::integer(atom(*at, &row) ? 1 : 0);
    J x;
    if (to_num(row.get(sval(src.get("col"))), x)) return x;
    return J::integer(0);
}

bool is_stateful(const J& fn) {
    const std::string& k = sval(fn.get("kind"));
    return k == "agg" || k == "counter" || k == "fsm";
}

J init_state(const J& fn) {
    const std::string& kind = sval(fn.get("kind"));
    J st = J::obj();
    if (kind == "agg") {
        st.set("s", J::integer(0));
        st.set("n", J::integer(0));
        st.set("w", J::arr());
    } else if (kind == "counter") {
        st.set("v", J::null());
        st.set("p", J::null());
        st.set("started", J::boolean(false));
    } else {
        st.set("v", fn.get("init"));
    }
    return st;
}

J step(const J& fn, J& st, const J& row) {
    const std::string& kind = sval(fn.get("kind"));
    if (kind == "agg") {
        J x = src_val(fn.get("src"), row);
        const J& w = fn.get("window");
        J s;
        long long n;
        if (w.k == J::Null) {
            st.set("s", add(st.get("s"), x));
            st.set("n", J::integer(st.get("n").i + 1));
            s = st.get("s");
            n = st.get("n").i;
        } else {
            J* win = st.find("w");
            if (!win) { st.set("w", J::arr()); win = st.find("w"); }
            win->a.push_back(x);
            long long wl = (long long)num_d(w);
            while ((long long)win->a.size() > wl) win->a.erase(win->a.begin());
            s = J::integer(0);
            for (const J& v : win->a) s = add(s, v);
            n = (long long)win->a.size();
        }
        if (truthy(fn.get("mean"))) s = J::dbl(num_d(s) / (double)n);
        return out_num(sval(fn.get("out")), add(mul(fn.get("a"), s), fn.get("b")));
    }
    if (kind == "counter") {
        const J& c = fn.get("cond");
        const std::string& t = sval(c.get("t"));
        bool started = truthy(st.get("started"));
        J cur;
        bool hit;
        if (t == "change") {
            cur = row.get(sval(c.get("col")));
            hit = started && !same(cur, st.get("p"));
        } else {
            bool cb = atom(c.get("atom"), &row);
            cur = J::boolean(cb);
            bool p = truthy(st.get("p"));
            if (t == "flip") hit = started && cb != p;
            else if (t == "rise") hit = cb && !(started && p);
            else hit = cb;
        }
        J v = started ? st.get("v") : fn.get("start");
        if (hit) v = add(v, fn.get("step"));
        st.set("v", v);
        st.set("p", cur);
        st.set("started", J::boolean(true));
        return out_num(sval(fn.get("out")), v);
    }
    const J& rules = fn.get("rules");
    for (const J& r : rules.a) {
        if (r.a.size() >= 2 && atom(r.a[0], &row)) {
            st.set("v", r.a[1]);
            break;
        }
    }
    return st.get("v");
}

J value(const J& fn, const J& row) {
    const std::string& kind = sval(fn.get("kind"));
    if (kind == "col") return apply_op(sval(fn.get("op")), row.get(sval(fn.get("col"))));
    if (kind == "const") return fn.get("value");
    if (kind == "linear") {
        const J& x = row.get(sval(fn.get("col")));
        const J& a = fn.get("a");
        const J& b = fn.get("b");
        if (truthy(fn.get("str"))) {
            J xn;
            if (!to_num(x, xn)) return x;
            return J::str(fmt_num(add(mul(a, xn), b)));
        }
        if (!is_num(x)) return x;
        return add(mul(a, x), b);
    }
    if (kind == "affix") {
        const J& x = row.get(sval(fn.get("col")));
        if (x.k == J::Null) return J::null();
        J s = apply_op(sval(fn.get("op")), J::str(stringish(x)));
        return J::str(sval(fn.get("prefix")) + s.s + sval(fn.get("suffix")));
    }
    if (kind == "split") {
        const J& x = row.get(sval(fn.get("col")));
        if (x.k == J::Null) return J::null();
        std::string s = stringish(x);
        const std::string& sep = sval(fn.get("sep"));
        std::vector<std::string> parts;
        if (sep.empty()) {
            parts.push_back(s);
        } else {
            std::size_t pos = 0;
            for (;;) {
                std::size_t f = s.find(sep, pos);
                if (f == std::string::npos) { parts.push_back(s.substr(pos)); break; }
                parts.push_back(s.substr(pos, f - pos));
                pos = f + sep.size();
            }
        }
        long long idx = fn.get("index").i;
        long long n = (long long)parts.size();
        if (idx < 0) idx += n;
        if (idx < 0 || idx >= n) return J::str("");
        return J::str(parts[(std::size_t)idx]);
    }
    if (kind == "combine") {
        const J& cols = fn.get("cols");
        std::string c1 = cols.a.size() > 0 ? sval(cols.a[0]) : "";
        std::string c2 = cols.a.size() > 1 ? sval(cols.a[1]) : "";
        return J::str(stringish(row.get(c1)) + sval(fn.get("sep")) + stringish(row.get(c2)));
    }
    return J::null();
}

Value to_value(const J& j) {
    Value v;
    switch (j.k) {
        case J::Null: v.type = ValueType::Null; break;
        case J::Bool: v.type = ValueType::Bool; v.bool_value = j.b; break;
        case J::Int: v.type = ValueType::Int; v.int_value = j.i; break;
        case J::Dbl: v.type = ValueType::Double; v.double_value = j.d; break;
        case J::Str: v.type = ValueType::String; v.string_value = j.s; break;
        default: v.type = ValueType::String; v.string_value = dumps(j); break;
    }
    return v;
}

uint64_t fnv64(const std::string& s, uint64_t h = 1469598103934665603ULL) {
    for (unsigned char c : s) { h ^= c; h *= 1099511628211ULL; }
    return h;
}

std::string hex64(uint64_t h) {
    char b[32];
    std::snprintf(b, sizeof b, "%016llx", (unsigned long long)h);
    return b;
}

// ---------------------------------------------------------------------------
// Window columns: partitioned / segmented windows with bounded lookahead
// ---------------------------------------------------------------------------

int wcmp(const J& x, const J& y) {
    if (is_num(x) && is_num(y)) {
        double a = num_d(x), b = num_d(y);
        return a < b ? -1 : (a > b ? 1 : 0);
    }
    std::string a = x.k == J::Str ? x.s : dumps(x), b = y.k == J::Str ? y.s : dumps(y);
    return a < b ? -1 : (a > b ? 1 : 0);
}

std::string wkey(const J& fn, const J& row) {
    J k = J::arr();
    for (const J& c : fn.get("part").a) k.a.push_back(row.get(sval(c)));
    return dumps(k);
}

bool wreset(const J& rs, const J& row, const J& prev) {
    const std::string& t = sval(rs.get("t"));
    if (t == "change") {
        const J& cols = rs.get("cols");
        for (std::size_t k = 0; k < cols.a.size(); ++k) {
            const J& pv = k < prev.a.size() ? prev.a[k] : J();
            if (!same(row.get(sval(cols.a[k])), pv)) return true;
        }
        return false;
    }
    if (t == "gap") {
        J x;
        if (!to_num(row.get(sval(rs.get("col"))), x)) return false;
        if (prev.a.empty() || !is_num(prev.a[0])) return false;
        double d = num_d(x) - num_d(prev.a[0]);
        double th = num_d(rs.get("th"));
        return sval(rs.get("op")) == ">" ? d > th : d >= th;
    }
    for (const J& a : rs.get("atoms").a) if (atom(a, &row)) return true;
    return false;
}

J wprev(const J& rs, const J& row) {
    if (rs.k != J::Obj) return J();
    const std::string& t = sval(rs.get("t"));
    J p = J::arr();
    if (t == "change") {
        for (const J& c : rs.get("cols").a) p.a.push_back(row.get(sval(c)));
        return p;
    }
    if (t == "gap") {
        J x;
        p.a.push_back(to_num(row.get(sval(rs.get("col"))), x) ? x : J());
        return p;
    }
    return J();
}

J wx(const J& fn, const J& row) {
    const std::string& op = sval(fn.get("op"));
    const J& v = row.get(sval(fn.get("col")));
    J x;
    bool ok = to_num(v, x);
    if (op == "rank" || op == "dense_rank") return ok ? x : v;
    return ok ? x : J::integer(0);
}

J wagg(const std::string& op, std::vector<J> xs) {
    if (op == "median") {
        std::stable_sort(xs.begin(), xs.end(), [](const J& a, const J& b) { return wcmp(a, b) < 0; });
        return xs[(xs.size() - 1) / 2];
    }
    J t = J::integer(0);
    for (const J& v : xs) t = add(t, v);
    if (op == "avg") return J::dbl(num_d(t) / (double)xs.size());
    return t;
}

typedef std::function<void(long long, const J&)> Emit;

void wresolve(const J& fn, J& ps, bool closed, const Emit& emit) {
    const std::string& op = sval(fn.get("op"));
    J& items = *ps.find("items");
    if (op == "from_end" || op == "rank" || op == "dense_rank") {
        if (!closed) return;
        long long n = ps.get("pos").i;
        if (op == "from_end") {
            for (const J& it : items.a) emit(it.a[0].i, J::integer(n - it.a[2].i + 1));
        } else {
            bool desc = truthy(fn.get("desc"));
            std::vector<J> ds;
            if (op == "dense_rank") {
                std::vector<J> s;
                for (const J& it : items.a) s.push_back(it.a[1]);
                std::stable_sort(s.begin(), s.end(), [](const J& a, const J& b) { return wcmp(a, b) < 0; });
                for (const J& x : s) if (ds.empty() || wcmp(ds.back(), x) != 0) ds.push_back(x);
                if (desc) std::reverse(ds.begin(), ds.end());
            }
            for (const J& it : items.a) {
                const J& x = it.a[1];
                long long r = 1;
                if (op == "rank") {
                    for (const J& o : items.a) {
                        int c = wcmp(o.a[1], x);
                        if (desc ? c > 0 : c < 0) ++r;
                    }
                } else {
                    for (std::size_t q = 0; q < ds.size(); ++q) if (wcmp(ds[q], x) == 0) { r = (long long)q + 1; break; }
                }
                emit(it.a[0].i, J::integer(r));
            }
        }
        items.a.clear();
        ps.set("res", J::integer(0));
        return;
    }
    const J& Lj = fn.get("L");
    const J& Rj = fn.get("R");
    bool Lnone = Lj.k == J::Null, Rnone = Rj.k == J::Null;
    long long L = Lnone ? 0 : (long long)num_d(Lj), R = Rnone ? 0 : (long long)num_d(Rj);
    long long j = ps.get("res").i;
    long long sz = (long long)items.a.size();
    while (j < sz) {
        if (!closed && (Rnone || j + R >= sz)) break;
        long long lo = Lnone ? 0 : std::max(0LL, j - L);
        long long hi = Rnone ? sz : std::min(sz, j + R + 1);
        std::vector<J> xs;
        for (long long q = lo; q < hi; ++q) xs.push_back(items.a[q].a[1]);
        J val;
        long long dn = ps.get("dn").i;
        if (Lnone && op != "median" && dn) {
            J t = ps.get("ds");
            for (const J& v : xs) t = add(t, v);
            val = op == "avg" ? J::dbl(num_d(t) / (double)(dn + (long long)xs.size())) : t;
        } else {
            val = wagg(op, xs);
        }
        emit(items.a[j].a[0].i, val);
        ++j;
    }
    if (closed) {
        items.a.clear();
        ps.set("res", J::integer(0));
        ps.set("ds", J::integer(0));
        ps.set("dn", J::integer(0));
        return;
    }
    long long drop;
    if (Lnone) {
        if (op == "median") drop = 0;
        else {
            drop = j;
            J ds = ps.get("ds");
            long long dn = ps.get("dn").i;
            for (long long q = 0; q < drop; ++q) { ds = add(ds, items.a[q].a[1]); ++dn; }
            ps.set("ds", ds);
            ps.set("dn", J::integer(dn));
        }
    } else {
        drop = std::max(0LL, j - L);
    }
    if (drop) items.a.erase(items.a.begin(), items.a.begin() + drop);
    ps.set("res", J::integer(j - drop));
}

void wfeed(const J& fn, J& wst, long long seq, const J& row, const Emit& emit) {
    std::string key = wkey(fn, row);
    J* parts = wst.find("parts");
    if (!parts) { wst.set("parts", J::obj()); parts = wst.find("parts"); }
    J* ps = parts->find(key);
    const J& rs = fn.get("reset");
    const std::string& op = sval(fn.get("op"));
    if (!ps) {
        J p = J::obj();
        p.set("seg", J::integer(1));
        p.set("pos", J::integer(0));
        p.set("prev", J());
        p.set("items", J::arr());
        p.set("res", J::integer(0));
        p.set("ds", J::integer(0));
        p.set("dn", J::integer(0));
        parts->set(key, p);
        ps = parts->find(key);
    } else if (rs.k == J::Obj && wreset(rs, row, ps->get("prev"))) {
        wresolve(fn, *ps, true, emit);
        ps->set("seg", J::integer(ps->get("seg").i + 1));
        ps->set("pos", J::integer(0));
    }
    ps->set("pos", J::integer(ps->get("pos").i + 1));
    ps->set("prev", wprev(rs, row));
    if (op == "rn") { emit(seq, ps->get("pos")); return; }
    if (op == "seg") { emit(seq, ps->get("seg")); return; }
    J it = J::arr();
    it.a.push_back(J::integer(seq));
    it.a.push_back(op == "from_end" ? J::integer(0) : wx(fn, row));
    it.a.push_back(ps->get("pos"));
    ps->find("items")->a.push_back(it);
    wresolve(fn, *ps, false, emit);
}

J wfinal(const J& fn, const J& v) {
    return out_num(sval(fn.get("out")), add(mul(fn.get("a"), v), fn.get("b")));
}

struct Spec {
    std::string text;
    std::string hash;
    std::string format;
    J filter;
    std::vector<std::string> names;
    std::vector<J> fns;
    std::vector<bool> stateful;
    std::vector<bool> kept;
    std::vector<bool> win;

    Spec() {
        text = "@SPEC@";
        J spec = parse_text(text);
        hash = hex64(fnv64(text)) + hex64(fnv64(text, 0x84222325cbf29ce4ULL));
        format = sval(spec.get("format"));
        filter = spec.get("filter");
        for (const J& c : spec.get("columns").a) {
            names.push_back(sval(c.get("name")));
            fns.push_back(c.get("fn"));
            stateful.push_back(is_stateful(c.get("fn")));
            kept.push_back(sval(c.get("fn").get("scope")) == "kept");
            win.push_back(sval(c.get("fn").get("kind")) == "win");
        }
    }
};

const Spec& spec() {
    static const Spec s;
    return s;
}

bool keep_row(const J* prev, const J& row, const J* nxt) {
    const J& f = spec().filter;
    if (f.k != J::Arr || f.a.empty()) return true;
    for (const J& term : f.a) {
        bool ok = true;
        for (const J& a : term.a) {
            if (!cond(a, prev, row, nxt)) { ok = false; break; }
        }
        if (ok) return true;
    }
    return false;
}

// ---------------------------------------------------------------------------
// Streaming readers
// ---------------------------------------------------------------------------

void skip_bom(std::istream& in) {
    if (in.peek() == 0xEF) {
        in.get();
        if (in.peek() == 0xBB) {
            in.get();
            if (in.peek() == 0xBF) { in.get(); return; }
            in.unget();
        }
        in.unget();
    }
}

struct Reader {
    std::ifstream in;
    std::string fmt;
    bool header_done = false;
    std::vector<std::string> header;
    bool json_started = false;
    bool json_done = false;

    Reader(const std::string& path, const std::string& f) : in(path, std::ios::binary), fmt(f) {
        if (!in) throw std::runtime_error("cannot open " + path);
        skip_bom(in);
    }

    // CSV (excel dialect) or TSV (QUOTE_NONE) record reader.
    bool record(std::vector<std::string>& rec) {
        char delim = fmt == "csv" ? ',' : '\t';
        bool quoting = fmt == "csv";
        rec.clear();
        std::string cur;
        bool any = false, in_q = false, start = true;
        for (;;) {
            int c = in.get();
            if (c == EOF) {
                if (!any) return false;
                rec.push_back(cur);
                return true;
            }
            if (in_q) {
                if (c == '"') {
                    if (in.peek() == '"') { in.get(); cur += '"'; }
                    else in_q = false;
                } else {
                    cur += (char)c;
                }
                continue;
            }
            if (c == '\n' || c == '\r') {
                if (c == '\r' && in.peek() == '\n') in.get();
                if (!any) continue;
                rec.push_back(cur);
                return true;
            }
            any = true;
            if (c == delim) { rec.push_back(cur); cur.clear(); start = true; continue; }
            if (quoting && c == '"' && start) { in_q = true; start = false; continue; }
            cur += (char)c;
            start = false;
        }
    }

    bool next(J& row) {
        if (fmt == "csv" || fmt == "tsv") {
            std::vector<std::string> rec;
            for (;;) {
                if (!record(rec)) return false;
                if (rec.empty() || (rec.size() == 1 && rec[0].empty())) continue;
                if (!header_done) { header = rec; header_done = true; continue; }
                row = J::obj();
                for (std::size_t k = 0; k < header.size(); ++k)
                    row.set(header[k], J::str(k < rec.size() ? rec[k] : std::string()));
                return true;
            }
        }
        if (fmt == "jsonl") {
            std::string line;
            while (std::getline(in, line)) {
                std::string t = strip(line);
                if (t.empty()) continue;
                J v = parse_text(t);
                if (v.k != J::Obj) continue;
                row = v;
                return true;
            }
            return false;
        }
        // json: top-level array of objects, parsed one element at a time
        if (json_done) return false;
        Src s(in);
        if (!json_started) {
            for (;;) {
                int c = s.get();
                if (c == EOF) { json_done = true; return false; }
                if (c == '[') break;
            }
            json_started = true;
        }
        for (;;) {
            s.ws();
            int c = s.peek();
            if (c == EOF || c == ']') { json_done = true; return false; }
            if (c == ',') { s.get(); continue; }
            J v = parse_value(s);
            if (v.k == J::Obj) { row = v; return true; }
        }
    }
};

} // namespace

// ---------------------------------------------------------------------------
// DynamicPreprocessor
// ---------------------------------------------------------------------------

struct DynamicPreprocessor::Impl {
    std::size_t buffer = 1024;
    bool use_cache = false;
    std::string cache_dir;

    std::unique_ptr<Reader> reader;
    bool active = false;
    bool finished = false;
    long long skip = 0;
    long long idx = 0;

    // stream state
    long long pos = 0;
    bool has_prev = false;
    J prev;
    bool has_pend = false;
    J pend_row;
    J pend_vals;
    std::vector<J> cols;
    std::deque<J> wq;
    long long wbase = 0;
    bool eof_seen = false;

    // cache
    std::string state_file;
    J sig;

    void fresh() {
        const Spec& sp = spec();
        pos = 0;
        has_prev = false;
        prev = J();
        has_pend = false;
        pend_row = J();
        pend_vals = J();
        cols.assign(sp.fns.size(), J());
        for (std::size_t k = 0; k < sp.fns.size(); ++k)
            if (sp.stateful[k]) cols[k] = init_state(sp.fns[k]);
            else if (sp.win[k]) { cols[k] = J::obj(); cols[k].set("parts", J::obj()); }
        wq.clear();
        wbase = 0;
    }

    J stream_json() const {
        const Spec& sp = spec();
        J st = J::obj();
        st.set("pos", J::integer(pos));
        st.set("prev", has_prev ? prev : J::null());
        if (has_pend) {
            J p = J::arr();
            p.a.push_back(pend_row);
            p.a.push_back(pend_vals);
            st.set("pend", p);
        } else {
            st.set("pend", J::null());
        }
        J c = J::obj();
        for (std::size_t k = 0; k < sp.fns.size(); ++k)
            if (sp.stateful[k] || sp.win[k]) c.set(std::to_string(k), cols[k]);
        st.set("cols", c);
        J q = J::arr();
        for (const J& e : wq) q.a.push_back(e);
        st.set("wq", q);
        st.set("wbase", J::integer(wbase));
        return st;
    }

    bool load_stream(const J& st) {
        const Spec& sp = spec();
        if (st.k != J::Obj) return false;
        const J& p = st.get("pos");
        if (p.k != J::Int) return false;
        fresh();
        pos = p.i;
        const J& pr = st.get("prev");
        has_prev = pr.k == J::Obj;
        if (has_prev) prev = pr;
        const J& pe = st.get("pend");
        has_pend = pe.k == J::Arr && pe.a.size() == 2;
        if (has_pend) { pend_row = pe.a[0]; pend_vals = pe.a[1]; }
        const J& c = st.get("cols");
        for (std::size_t k = 0; k < sp.fns.size(); ++k) {
            if (!sp.stateful[k] && !sp.win[k]) continue;
            const J* v = c.find(std::to_string(k));
            if (!v || v->k != J::Obj) { fresh(); return false; }
            cols[k] = *v;
        }
        const J& q = st.get("wq");
        if (q.k == J::Arr) for (const J& e : q.a) wq.push_back(e);
        const J& wb = st.get("wbase");
        if (wb.k == J::Int) wbase = wb.i;
        return true;
    }

    void save(bool done) {
        if (!use_cache) return;
        J data = J::obj();
        data.set("sig", sig);
        data.set("stream", stream_json());
        data.set("done", J::boolean(done));
        std::string tmp = state_file + ".tmp";
        {
            std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
            f << dumps(data);
        }
        std::error_code ec;
        fs::rename(tmp, state_file, ec);
    }

    void open(const std::string& path_in) {
        std::error_code ec;
        fs::path ap = fs::absolute(fs::path(path_in), ec);
        std::string path = ec ? path_in : ap.lexically_normal().string();
        reader.reset(new Reader(path, spec().format));
        fresh();
        if (use_cache) {
            long long size = (long long)fs::file_size(path, ec);
            if (ec) size = -1;
            auto mt = fs::last_write_time(path, ec);
            long long mns = ec ? 0 : (long long)std::chrono::duration_cast<std::chrono::nanoseconds>(mt.time_since_epoch()).count();
            sig = J::obj();
            sig.set("path", J::str(path));
            sig.set("size", J::integer(size));
            sig.set("mtime_ns", J::integer(mns));
            sig.set("spec", J::str(spec().hash));
            fs::path dir = fs::path(cache_dir) / hex64(fnv64(spec().hash + std::string(1, '\0') + path));
            fs::create_directories(dir, ec);
            state_file = (dir / "state.json").string();
            std::ifstream f(state_file, std::ios::binary);
            if (f) {
                std::stringstream ss;
                ss << f.rdbuf();
                try {
                    J prevst = parse_text(ss.str());
                    if (prevst.k == J::Obj && dumps(prevst.get("sig")) == dumps(sig) &&
                        !truthy(prevst.get("done"))) {
                        if (!load_stream(prevst.get("stream"))) fresh();
                    }
                } catch (const std::exception&) {
                    fresh();
                }
            }
            save(false);
        }
        skip = pos;
        idx = 0;
        eof_seen = false;
        active = true;
        finished = false;
    }

    J read_vals(const J& row) {
        const Spec& sp = spec();
        J vals = J::obj();
        for (std::size_t k = 0; k < sp.fns.size(); ++k)
            if (sp.stateful[k] && !sp.kept[k]) vals.set(std::to_string(k), step(sp.fns[k], cols[k], row));
        return vals;
    }

    bool decide(const J& row, const J& vals, const J* nxt, Row& out) {
        const Spec& sp = spec();
        bool keep = keep_row(has_prev ? &prev : nullptr, row, nxt);
        prev = row;
        has_prev = true;
        if (!keep) return false;
        out.clear();
        for (std::size_t k = 0; k < sp.fns.size(); ++k) {
            J v;
            if (sp.win[k]) {
                v = vals.get(std::to_string(k));
            } else if (sp.stateful[k]) {
                if (sp.kept[k]) v = step(sp.fns[k], cols[k], row);
                else v = vals.get(std::to_string(k));
            } else {
                v = value(sp.fns[k], row);
            }
            out[sp.names[k]] = to_value(v);
        }
        return true;
    }

    Emit emitter(std::size_t k) {
        return [this, k](long long seq, const J& v) {
            J& e = wq[(std::size_t)(seq - wbase)];
            e.a[1].set(std::to_string(k), wfinal(spec().fns[k], v));
            e.a[2] = J::integer(e.a[2].i - 1);
        };
    }

    void win_push(const J& row) {
        const Spec& sp = spec();
        long long seq = wbase + (long long)wq.size();
        long long need = 0;
        for (std::size_t k = 0; k < sp.fns.size(); ++k) if (sp.win[k]) ++need;
        J e = J::arr();
        e.a.push_back(row);
        e.a.push_back(J::obj());
        e.a.push_back(J::integer(need));
        wq.push_back(e);
        for (std::size_t k = 0; k < sp.fns.size(); ++k)
            if (sp.win[k]) wfeed(sp.fns[k], cols[k], seq, row, emitter(k));
    }

    void win_close() {
        const Spec& sp = spec();
        for (std::size_t k = 0; k < sp.fns.size(); ++k) {
            if (!sp.win[k]) continue;
            J* parts = cols[k].find("parts");
            if (!parts) continue;
            for (J& ps : parts->a) wresolve(sp.fns[k], ps, true, emitter(k));
        }
    }

    // Move one resolved row from the window queue through the filter stage.
    bool advance(Row& out, bool& got) {
        got = false;
        if (wq.empty() || wq.front().a[2].i > 0) return false;
        J e = std::move(wq.front());
        wq.pop_front();
        ++wbase;
        J row = std::move(e.a[0]);
        J vals = read_vals(row);
        const J& wv = e.a[1];
        for (std::size_t n = 0; n < wv.keys.size(); ++n) vals.set(wv.keys[n], wv.a[n]);
        if (has_pend) {
            J prow = std::move(pend_row);
            J pvals = std::move(pend_vals);
            got = decide(prow, pvals, &row, out);
        }
        pend_row = std::move(row);
        pend_vals = std::move(vals);
        has_pend = true;
        return true;
    }

    bool next(Row& out) {
        if (!active || finished) return false;
        for (;;) {
            bool got = false;
            if (advance(out, got)) {
                if (got) { save(false); return true; }
                continue;
            }
            if (eof_seen) break;
            J row;
            if (reader->next(row)) {
                ++idx;
                if (idx <= skip) continue;
                win_push(row);
                pos = idx;
                continue;
            }
            eof_seen = true;
            win_close();
        }
        if (has_pend) {
            J prow = std::move(pend_row);
            J pvals = std::move(pend_vals);
            has_pend = false;
            pend_row = J();
            pend_vals = J();
            if (decide(prow, pvals, nullptr, out)) { save(false); return true; }
        }
        finished = true;
        save(true);
        return false;
    }
};

DynamicPreprocessor::DynamicPreprocessor(std::size_t buffer) : impl_(new Impl()) {
    impl_->buffer = buffer < 1 ? 1 : buffer;
}

DynamicPreprocessor::DynamicPreprocessor(std::size_t buffer, const std::string& cache_dir) : impl_(new Impl()) {
    impl_->buffer = buffer < 1 ? 1 : buffer;
    impl_->use_cache = !cache_dir.empty();
    impl_->cache_dir = cache_dir;
}

DynamicPreprocessor::~DynamicPreprocessor() = default;

void DynamicPreprocessor::open(const std::string& path) { impl_->open(path); }

bool DynamicPreprocessor::next(Row& out) { return impl_->next(out); }

} // namespace @MODULE@
