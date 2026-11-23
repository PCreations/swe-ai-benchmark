#include "dynamic_preprocessor.h"

#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
#include <deque>
#include <set>
#include <fstream>
#include <stdexcept>
#include <utility>
#include <vector>

#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

namespace @@NS@@ {
namespace {

// ---------------------------------------------------------------------------
// JSON
// ---------------------------------------------------------------------------
struct J {
    enum T { N, B, I, D, S, A, O } t = N;
    bool b = false;
    long long i = 0;
    double d = 0.0;
    std::string s;
    std::vector<J> a;
    std::vector<std::pair<std::string, J>> o;
    const J* get(const std::string& k) const {
        for (auto it = o.rbegin(); it != o.rend(); ++it)
            if (it->first == k) return &it->second;
        return nullptr;
    }
};

[[noreturn]] void jfail() { throw std::runtime_error("invalid JSON"); }

void put_utf8(std::string& out, unsigned long cp) {
    if (cp < 0x80) {
        out += (char)cp;
    } else if (cp < 0x800) {
        out += (char)(0xC0 | (cp >> 6));
        out += (char)(0x80 | (cp & 0x3F));
    } else if (cp < 0x10000) {
        out += (char)(0xE0 | (cp >> 12));
        out += (char)(0x80 | ((cp >> 6) & 0x3F));
        out += (char)(0x80 | (cp & 0x3F));
    } else {
        out += (char)(0xF0 | (cp >> 18));
        out += (char)(0x80 | ((cp >> 12) & 0x3F));
        out += (char)(0x80 | ((cp >> 6) & 0x3F));
        out += (char)(0x80 | (cp & 0x3F));
    }
}

struct JParser {
    const std::string& s;
    size_t p = 0;
    explicit JParser(const std::string& src) : s(src) {}
    void ws() {
        while (p < s.size() && (s[p] == ' ' || s[p] == '\t' || s[p] == '\n' || s[p] == '\r')) p++;
    }
    bool lit(const char* w) {
        size_t n = std::strlen(w);
        if (s.compare(p, n, w) == 0) {
            p += n;
            return true;
        }
        return false;
    }
    J parse() {
        J v = val();
        ws();
        if (p != s.size()) jfail();
        return v;
    }
    unsigned hex4() {
        if (p + 4 > s.size()) jfail();
        unsigned v = 0;
        for (int k = 0; k < 4; k++) {
            char c = s[p++];
            v <<= 4;
            if (c >= '0' && c <= '9') v |= (unsigned)(c - '0');
            else if (c >= 'a' && c <= 'f') v |= (unsigned)(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') v |= (unsigned)(c - 'A' + 10);
            else jfail();
        }
        return v;
    }
    std::string str() {
        p++;
        std::string out;
        while (true) {
            if (p >= s.size()) jfail();
            char c = s[p++];
            if (c == '"') break;
            if (c != '\\') {
                out += c;
                continue;
            }
            if (p >= s.size()) jfail();
            char e = s[p++];
            switch (e) {
                case '"': out += '"'; break;
                case '\\': out += '\\'; break;
                case '/': out += '/'; break;
                case 'b': out += '\b'; break;
                case 'f': out += '\f'; break;
                case 'n': out += '\n'; break;
                case 'r': out += '\r'; break;
                case 't': out += '\t'; break;
                case 'u': {
                    unsigned long cp = hex4();
                    if (cp >= 0xD800 && cp < 0xDC00 && p + 6 <= s.size() && s[p] == '\\' && s[p + 1] == 'u') {
                        size_t save = p;
                        p += 2;
                        unsigned long lo = hex4();
                        if (lo >= 0xDC00 && lo < 0xE000) cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                        else p = save;
                    }
                    put_utf8(out, cp);
                    break;
                }
                default: jfail();
            }
        }
        return out;
    }
    J val() {
        ws();
        if (p >= s.size()) jfail();
        J v;
        char c = s[p];
        if (c == '{') {
            p++;
            v.t = J::O;
            ws();
            if (p < s.size() && s[p] == '}') {
                p++;
                return v;
            }
            while (true) {
                ws();
                if (p >= s.size() || s[p] != '"') jfail();
                std::string k = str();
                ws();
                if (p >= s.size() || s[p] != ':') jfail();
                p++;
                J x = val();
                v.o.emplace_back(std::move(k), std::move(x));
                ws();
                if (p < s.size() && s[p] == ',') { p++; continue; }
                if (p < s.size() && s[p] == '}') { p++; break; }
                jfail();
            }
            return v;
        }
        if (c == '[') {
            p++;
            v.t = J::A;
            ws();
            if (p < s.size() && s[p] == ']') {
                p++;
                return v;
            }
            while (true) {
                v.a.push_back(val());
                ws();
                if (p < s.size() && s[p] == ',') { p++; continue; }
                if (p < s.size() && s[p] == ']') { p++; break; }
                jfail();
            }
            return v;
        }
        if (c == '"') {
            v.t = J::S;
            v.s = str();
            return v;
        }
        if (lit("true")) { v.t = J::B; v.b = true; return v; }
        if (lit("false")) { v.t = J::B; v.b = false; return v; }
        if (lit("null")) return v;
        if (lit("NaN")) { v.t = J::D; v.d = NAN; return v; }
        if (lit("Infinity")) { v.t = J::D; v.d = INFINITY; return v; }
        if (lit("-Infinity")) { v.t = J::D; v.d = -INFINITY; return v; }
        size_t st = p;
        bool is_int = true;
        if (p < s.size() && s[p] == '-') p++;
        size_t nd = 0;
        while (p < s.size() && s[p] >= '0' && s[p] <= '9') { p++; nd++; }
        if (nd == 0) jfail();
        if (p < s.size() && s[p] == '.') {
            is_int = false;
            p++;
            while (p < s.size() && s[p] >= '0' && s[p] <= '9') p++;
        }
        if (p < s.size() && (s[p] == 'e' || s[p] == 'E')) {
            is_int = false;
            p++;
            if (p < s.size() && (s[p] == '+' || s[p] == '-')) p++;
            while (p < s.size() && s[p] >= '0' && s[p] <= '9') p++;
        }
        std::string num = s.substr(st, p - st);
        if (is_int) {
            errno = 0;
            long long x = std::strtoll(num.c_str(), nullptr, 10);
            if (errno != ERANGE) {
                v.t = J::I;
                v.i = x;
                return v;
            }
        }
        v.t = J::D;
        v.d = std::strtod(num.c_str(), nullptr);
        return v;
    }
};

J parse_json(const std::string& s) {
    JParser ps(s);
    return ps.parse();
}

// ---------------------------------------------------------------------------
// Values and Python-compatible numerics
// ---------------------------------------------------------------------------
Value v_null() { Value v; v.type = ValueType::Null; v.bool_value = false; v.int_value = 0; v.double_value = 0.0; return v; }
Value v_bool(bool b) { Value v = v_null(); v.type = ValueType::Bool; v.bool_value = b; return v; }
Value v_int(long long i) { Value v = v_null(); v.type = ValueType::Int; v.int_value = i; return v; }
Value v_double(double d) { Value v = v_null(); v.type = ValueType::Double; v.double_value = d; return v; }
Value v_str(std::string s) { Value v = v_null(); v.type = ValueType::String; v.string_value = std::move(s); return v; }

const Value& null_value() {
    static const Value nv = v_null();
    return nv;
}

std::string py_repr(double x) {
    if (std::isnan(x)) return "nan";
    if (std::isinf(x)) return x > 0 ? "inf" : "-inf";
    char buf[64];
    int prec = 1;
    for (; prec <= 17; prec++) {
        std::snprintf(buf, sizeof buf, "%.*e", prec - 1, x);
        if (std::strtod(buf, nullptr) == x) break;
    }
    if (prec > 17) std::snprintf(buf, sizeof buf, "%.16e", x);
    std::string t(buf);
    bool neg = false;
    size_t i = 0;
    if (t[0] == '-') { neg = true; i = 1; }
    size_t epos = t.find('e');
    std::string digits;
    for (size_t k = i; k < epos; k++)
        if (t[k] != '.') digits += t[k];
    int exp10 = std::atoi(t.c_str() + epos + 1);
    while (digits.size() > 1 && digits.back() == '0') digits.pop_back();
    int decpt = exp10 + 1;
    std::string out;
    if (decpt > -4 && decpt <= 16) {
        int nd = (int)digits.size();
        if (decpt <= 0) {
            out = "0." + std::string((size_t)(-decpt), '0') + digits;
        } else if (decpt >= nd) {
            out = digits + std::string((size_t)(decpt - nd), '0') + ".0";
        } else {
            out = digits.substr(0, (size_t)decpt) + "." + digits.substr((size_t)decpt);
        }
    } else {
        out = digits.substr(0, 1);
        if (digits.size() > 1) out += "." + digits.substr(1);
        int e = decpt - 1;
        char eb[16];
        std::snprintf(eb, sizeof eb, "e%c%02d", e < 0 ? '-' : '+', e < 0 ? -e : e);
        out += eb;
    }
    return neg ? "-" + out : out;
}

std::string int_str(double x) {
    char buf[400];
    std::snprintf(buf, sizeof buf, "%.0f", x);
    std::string s(buf);
    if (s == "-0") s = "0";
    return s;
}

std::string fixed_str(double x, int d) {
    if (d < 0) d = 0;
    std::vector<char> buf((size_t)d + 400);
    std::snprintf(buf.data(), buf.size(), "%.*f", d, x);
    return std::string(buf.data());
}

struct Num {
    bool is_int = true;
    long long i = 0;
    double d = 0.0;
    double f() const { return is_int ? (double)i : d; }
};
Num n_int(long long i) { Num n; n.is_int = true; n.i = i; return n; }
Num n_dbl(double d) { Num n; n.is_int = false; n.d = d; return n; }

Num n_add(Num a, Num b) {
    if (a.is_int && b.is_int) {
        long long r;
        if (!__builtin_add_overflow(a.i, b.i, &r)) return n_int(r);
    }
    return n_dbl(a.f() + b.f());
}
Num n_sub(Num a, Num b) {
    if (a.is_int && b.is_int) {
        long long r;
        if (!__builtin_sub_overflow(a.i, b.i, &r)) return n_int(r);
    }
    return n_dbl(a.f() - b.f());
}
Num n_mul(Num a, Num b) {
    if (a.is_int && b.is_int) {
        long long r;
        if (!__builtin_mul_overflow(a.i, b.i, &r)) return n_int(r);
    }
    return n_dbl(a.f() * b.f());
}
Num n_abs(Num a) {
    if (a.is_int) return n_int(a.i < 0 ? -a.i : a.i);
    return n_dbl(std::fabs(a.d));
}
bool n_lt(Num a, Num b) { return (a.is_int && b.is_int) ? a.i < b.i : a.f() < b.f(); }
bool n_eq(Num a, Num b) { return (a.is_int && b.is_int) ? a.i == b.i : a.f() == b.f(); }
bool n_ge(Num a, Num b) { return (a.is_int && b.is_int) ? a.i >= b.i : a.f() >= b.f(); }

Value num_value(Num n) { return n.is_int ? v_int(n.i) : v_double(n.d); }

Num value_num(const Value& v) {
    switch (v.type) {
        case ValueType::Int: return n_int(v.int_value);
        case ValueType::Double: return n_dbl(v.double_value);
        case ValueType::Bool: return n_int(v.bool_value ? 1 : 0);
        default: return n_int(0);
    }
}

bool is_space_ascii(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f' || (c >= 0x1c && c <= 0x1f);
}

bool num_str(const std::string& s, size_t& b, size_t& e) {
    size_t i = 0, n = s.size();
    while (i < n && is_space_ascii((unsigned char)s[i])) i++;
    size_t j = n;
    while (j > i && is_space_ascii((unsigned char)s[j - 1])) j--;
    b = i;
    e = j;
    if (i == j) return false;
    if (s[i] == '+' || s[i] == '-') i++;
    size_t d1 = 0;
    while (i < j && s[i] >= '0' && s[i] <= '9') { i++; d1++; }
    if (d1 > 0) {
        if (i < j && s[i] == '.') {
            i++;
            while (i < j && s[i] >= '0' && s[i] <= '9') i++;
        }
    } else {
        if (!(i < j && s[i] == '.')) return false;
        i++;
        size_t d2 = 0;
        while (i < j && s[i] >= '0' && s[i] <= '9') { i++; d2++; }
        if (d2 == 0) return false;
    }
    if (i < j && (s[i] == 'e' || s[i] == 'E')) {
        i++;
        if (i < j && (s[i] == '+' || s[i] == '-')) i++;
        size_t d3 = 0;
        while (i < j && s[i] >= '0' && s[i] <= '9') { i++; d3++; }
        if (d3 == 0) return false;
    }
    return i == j;
}

std::optional<Num> to_num(const Value& v) {
    switch (v.type) {
        case ValueType::Int: return n_int(v.int_value);
        case ValueType::Double:
            if (std::isfinite(v.double_value)) return n_dbl(v.double_value);
            return std::nullopt;
        case ValueType::String: {
            size_t b, e;
            if (num_str(v.string_value, b, e)) {
                std::string t = v.string_value.substr(b, e - b);
                return n_dbl(std::strtod(t.c_str(), nullptr));
            }
            return std::nullopt;
        }
        default: return std::nullopt;
    }
}

std::string tostr(const Value& v) {
    switch (v.type) {
        case ValueType::Null: return "";
        case ValueType::Bool: return v.bool_value ? "true" : "false";
        case ValueType::Int: return std::to_string(v.int_value);
        case ValueType::Double: {
            double x = v.double_value;
            if (std::isfinite(x) && std::floor(x) == x && std::fabs(x) < 1e21) return int_str(x);
            return py_repr(x);
        }
        default: return v.string_value;
    }
}

bool veq(const Value& a, const Value& b) {
    if (a.type == ValueType::Null || b.type == ValueType::Null)
        return a.type == ValueType::Null && b.type == ValueType::Null;
    if (a.type == ValueType::Bool || b.type == ValueType::Bool)
        return a.type == b.type && a.bool_value == b.bool_value;
    if (a.type == ValueType::String || b.type == ValueType::String)
        return a.type == b.type && a.string_value == b.string_value;
    return n_eq(value_num(a), value_num(b));
}

// ---- UTF-8 helpers (strip / lower / upper) ----
std::vector<unsigned long> decode_utf8(const std::string& s) {
    std::vector<unsigned long> out;
    size_t i = 0, n = s.size();
    while (i < n) {
        unsigned char c = (unsigned char)s[i];
        unsigned long cp;
        int len;
        if (c < 0x80) { cp = c; len = 1; }
        else if ((c >> 5) == 6) { cp = c & 0x1F; len = 2; }
        else if ((c >> 4) == 14) { cp = c & 0x0F; len = 3; }
        else if ((c >> 3) == 30) { cp = c & 0x07; len = 4; }
        else { cp = c; len = 1; }
        if (i + (size_t)len > n) { cp = c; len = 1; }
        for (int k = 1; k < len; k++) cp = (cp << 6) | ((unsigned char)s[i + (size_t)k] & 0x3F);
        out.push_back(cp);
        i += (size_t)len;
    }
    return out;
}

std::string encode_utf8(const std::vector<unsigned long>& cps) {
    std::string out;
    for (unsigned long cp : cps) put_utf8(out, cp);
    return out;
}

bool is_uspace(unsigned long c) {
    return (c < 0x80 && is_space_ascii((unsigned char)c)) || c == 0x85 || c == 0xA0 || c == 0x1680 ||
           (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 || c == 0x202F || c == 0x205F || c == 0x3000;
}

std::string py_strip(const std::string& s) {
    std::vector<unsigned long> cps = decode_utf8(s);
    size_t i = 0, j = cps.size();
    while (i < j && is_uspace(cps[i])) i++;
    while (j > i && is_uspace(cps[j - 1])) j--;
    return encode_utf8(std::vector<unsigned long>(cps.begin() + (long)i, cps.begin() + (long)j));
}

unsigned long cp_lower(unsigned long c) {
    if (c >= 'A' && c <= 'Z') return c + 32;
    if (c < 0x80) return c;
    if ((c >= 0xC0 && c <= 0xDE && c != 0xD7)) return c + 32;
    if (c >= 0x100 && c <= 0x137 && c % 2 == 0) return c + 1;
    if (c >= 0x139 && c <= 0x148 && c % 2 == 1) return c + 1;
    if (c >= 0x14A && c <= 0x177 && c % 2 == 0) return c + 1;
    if (c == 0x178) return 0xFF;
    if (c >= 0x179 && c <= 0x17E && c % 2 == 1) return c + 1;
    if (c >= 0x391 && c <= 0x3AB && c != 0x3A2) return c + 32;
    if (c >= 0x410 && c <= 0x42F) return c + 32;
    if (c >= 0x400 && c <= 0x40F) return c + 80;
    return c;
}

unsigned long cp_upper(unsigned long c) {
    if (c >= 'a' && c <= 'z') return c - 32;
    if (c < 0x80) return c;
    if (c == 0xB5) return 0x39C;
    if ((c >= 0xE0 && c <= 0xFE && c != 0xF7)) return c - 32;
    if (c == 0xFF) return 0x178;
    if (c >= 0x101 && c <= 0x138 && c % 2 == 1 && c != 0x131) return c - 1;
    if (c >= 0x13A && c <= 0x149 && c % 2 == 0) return c - 1;
    if (c >= 0x14B && c <= 0x178 && c % 2 == 1) return c - 1;
    if (c >= 0x17A && c <= 0x17F && c % 2 == 0) return c - 1;
    if (c == 0x3C2) return 0x3A3;
    if (c >= 0x3B1 && c <= 0x3CB) return c - 32;
    if (c >= 0x430 && c <= 0x44F) return c - 32;
    if (c >= 0x450 && c <= 0x45F) return c - 80;
    return c;
}

std::string py_lower(const std::string& s) {
    std::vector<unsigned long> cps = decode_utf8(s);
    std::vector<unsigned long> out;
    for (unsigned long c : cps) {
        if (c == 0x130) { out.push_back('i'); out.push_back(0x307); }
        else out.push_back(cp_lower(c));
    }
    return encode_utf8(out);
}

std::string py_upper(const std::string& s) {
    std::vector<unsigned long> cps = decode_utf8(s);
    std::vector<unsigned long> out;
    for (unsigned long c : cps) {
        if (c == 0xDF) { out.push_back('S'); out.push_back('S'); }
        else out.push_back(cp_upper(c));
    }
    return encode_utf8(out);
}

std::vector<std::string> py_split(const std::string& s, const std::string& sep) {
    std::vector<std::string> parts;
    if (sep.empty()) {
        parts.push_back(s);
        return parts;
    }
    size_t start = 0;
    while (true) {
        size_t k = s.find(sep, start);
        if (k == std::string::npos) break;
        parts.push_back(s.substr(start, k - start));
        start = k + sep.size();
    }
    parts.push_back(s.substr(start));
    return parts;
}

double py_round(double v, long long d) {
    if (!std::isfinite(v)) return v;
    if (d > 330) return v;
    if (d < 0) {
        double p = std::pow(10.0, (double)(-d));
        return std::nearbyint(v / p) * p;
    }
    std::string s = fixed_str(v, (int)d);
    return std::strtod(s.c_str(), nullptr);
}

// ---------------------------------------------------------------------------
// Spec structures
// ---------------------------------------------------------------------------
bool truthy(const J* j) {
    if (!j) return false;
    switch (j->t) {
        case J::N: return false;
        case J::B: return j->b;
        case J::I: return j->i != 0;
        case J::D: return j->d != 0.0;
        case J::S: return !j->s.empty();
        case J::A: return !j->a.empty();
        default: return !j->o.empty();
    }
}

void write_json_str(std::string& out, const std::string& s) {
    out += '"';
    for (char ch : s) {
        unsigned char c = (unsigned char)ch;
        if (c == '"') out += "\\\"";
        else if (c == '\\') out += "\\\\";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else if (c == '\t') out += "\\t";
        else if (c < 0x20) {
            char b[8];
            std::snprintf(b, sizeof b, "\\u%04x", c);
            out += b;
        } else out += ch;
    }
    out += '"';
}

void write_json(std::string& out, const J& j) {
    switch (j.t) {
        case J::N: out += "null"; break;
        case J::B: out += j.b ? "true" : "false"; break;
        case J::I: out += std::to_string(j.i); break;
        case J::D: out += py_repr(j.d); break;
        case J::S: write_json_str(out, j.s); break;
        case J::A:
            out += '[';
            for (size_t k = 0; k < j.a.size(); k++) {
                if (k) out += ',';
                write_json(out, j.a[k]);
            }
            out += ']';
            break;
        default:
            out += '{';
            for (size_t k = 0; k < j.o.size(); k++) {
                if (k) out += ',';
                write_json_str(out, j.o[k].first);
                out += ':';
                write_json(out, j.o[k].second);
            }
            out += '}';
    }
}

Value j_value(const J& j) {
    switch (j.t) {
        case J::N: return v_null();
        case J::B: return v_bool(j.b);
        case J::I: return v_int(j.i);
        case J::D: return v_double(j.d);
        case J::S: return v_str(j.s);
        default: {
            std::string s;
            write_json(s, j);
            return v_str(s);
        }
    }
}

Num j_num(const J* j, Num dflt) {
    if (!j) return dflt;
    if (j->t == J::I) return n_int(j->i);
    if (j->t == J::D) return n_dbl(j->d);
    if (j->t == J::B) return n_int(j->b ? 1 : 0);
    return dflt;
}

std::string j_str(const J* j) { return (j && j->t == J::S) ? j->s : std::string(); }
long long j_int(const J* j, long long dflt) {
    if (!j) return dflt;
    if (j->t == J::I) return j->i;
    if (j->t == J::D) return (long long)j->d;
    if (j->t == J::B) return j->b ? 1 : 0;
    return dflt;
}

enum class Cmp { LT, LE, GT, GE, EQ, NE };
Cmp parse_cmp(const std::string& s) {
    if (s == "<") return Cmp::LT;
    if (s == "<=") return Cmp::LE;
    if (s == ">") return Cmp::GT;
    if (s == ">=") return Cmp::GE;
    if (s == "==") return Cmp::EQ;
    return Cmp::NE;
}

bool cmp_num(Num x, Cmp c, Num v) {
    switch (c) {
        case Cmp::LT: return n_lt(x, v);
        case Cmp::LE: return (x.is_int && v.is_int) ? x.i <= v.i : x.f() <= v.f();
        case Cmp::GT: return n_lt(v, x);
        case Cmp::GE: return n_ge(x, v);
        case Cmp::EQ: return n_eq(x, v);
        default: return !n_eq(x, v);
    }
}

struct Filter {
    enum K { CONST, AND, OR, NOT, SAME, EDGE, STATE, ATOM, GAP } k = CONST;
    bool absf = false;
    bool cval = true;
    std::vector<Filter> args;
    std::string col;
    long long rel = 0;
    bool neg = false, miss = false, num = false;
    int dir = 0;  // 0 rise, 1 fall, 2 any
    Cmp cmp = Cmp::EQ;
    Value value;
    Num nval;
};

Filter parse_filter(const J& j) {
    Filter f;
    std::string t = j_str(j.get("type"));
    if (t == "const") {
        f.k = Filter::CONST;
        f.cval = truthy(j.get("value"));
    } else if (t == "and" || t == "or") {
        f.k = t == "and" ? Filter::AND : Filter::OR;
        const J* a = j.get("args");
        if (a)
            for (const J& x : a->a) f.args.push_back(parse_filter(x));
    } else if (t == "not") {
        f.k = Filter::NOT;
        f.args.push_back(parse_filter(*j.get("arg")));
    } else if (t == "same") {
        f.k = Filter::SAME;
        f.col = j_str(j.get("col"));
        f.rel = j_int(j.get("rel"), 0);
        f.neg = truthy(j.get("neg"));
        f.miss = j.get("miss") ? truthy(j.get("miss")) : f.neg;
    } else if (t == "edge") {
        f.k = Filter::EDGE;
        f.args.push_back(parse_filter(*j.get("pred")));
        std::string d = j_str(j.get("dir"));
        f.dir = d == "rise" ? 0 : (d == "fall" ? 1 : 2);
    } else if (t == "gap") {
        f.k = Filter::GAP;
        f.col = j_str(j.get("col"));
        f.cmp = parse_cmp(j_str(j.get("cmp")));
        f.nval = j_num(j.get("value"), n_int(0));
        f.absf = truthy(j.get("abs"));
    } else if (t == "state") {
        f.k = Filter::STATE;
        const J* v = j.get("value");
        f.value = v ? j_value(*v) : v_null();
        f.cmp = j_str(j.get("cmp")) == "==" ? Cmp::EQ : Cmp::NE;
    } else {
        f.k = Filter::ATOM;
        f.col = j_str(j.get("col"));
        f.cmp = parse_cmp(j_str(j.get("cmp")));
        const J* v = j.get("value");
        f.value = v ? j_value(*v) : v_null();
        f.nval = j_num(v, n_int(0));
        f.rel = j_int(j.get("rel"), 0);
        f.num = truthy(j.get("num"));
    }
    return f;
}

const Value& getf(const Row* r, const std::string& col) {
    if (!r) return null_value();
    auto it = r->find(col);
    if (it == r->end()) return null_value();
    return it->second;
}

bool eval_filter(const Filter& f, const Row* r, const Row* p, const Row* n, const Value* s) {
    switch (f.k) {
        case Filter::CONST: return f.cval;
        case Filter::AND:
            for (const Filter& a : f.args)
                if (!eval_filter(a, r, p, n, s)) return false;
            return true;
        case Filter::OR:
            for (const Filter& a : f.args)
                if (eval_filter(a, r, p, n, s)) return true;
            return false;
        case Filter::NOT: return !eval_filter(f.args[0], r, p, n, s);
        case Filter::SAME: {
            const Row* o = f.rel < 0 ? p : n;
            if (!o) return f.miss;
            bool res = veq(getf(r, f.col), getf(o, f.col));
            return f.neg ? !res : res;
        }
        case Filter::EDGE: {
            if (!p) return false;
            bool a = eval_filter(f.args[0], p, nullptr, nullptr, nullptr);
            bool b = eval_filter(f.args[0], r, nullptr, nullptr, nullptr);
            if (f.dir == 0) return b && !a;
            if (f.dir == 1) return a && !b;
            return a != b;
        }
        case Filter::GAP: {
            if (!p) return false;
            std::optional<Num> a = to_num(getf(r, f.col)), b = to_num(getf(p, f.col));
            if (!a || !b) return false;
            Num d = n_sub(*a, *b);
            if (f.absf) d = n_abs(d);
            return cmp_num(d, f.cmp, f.nval);
        }
        case Filter::STATE: {
            const Value& sv = s ? *s : null_value();
            bool e = veq(sv, f.value);
            return f.cmp == Cmp::EQ ? e : !e;
        }
        default: {
            const Row* src = f.rel == 0 ? r : (f.rel < 0 ? p : n);
            const Value& x = getf(src, f.col);
            if (f.num) {
                std::optional<Num> xn = to_num(x);
                if (!xn) return false;
                return cmp_num(*xn, f.cmp, f.nval);
            }
            bool e = veq(x, f.value);
            return f.cmp == Cmp::EQ ? e : !e;
        }
    }
}

struct NumFmt {
    std::string kind;
    bool has_round = false;
    long long round = 0;
    long long digits = 0;
};

NumFmt parse_fmt(const J* j) {
    NumFmt f;
    if (!j) return f;
    f.kind = j_str(j->get("kind"));
    const J* r = j->get("round");
    if (r && r->t != J::N) {
        f.has_round = true;
        f.round = j_int(r, 0);
    }
    f.digits = j_int(j->get("digits"), 0);
    return f;
}

Value fmt_num(Num v, const NumFmt& f) {
    if (f.has_round) {
        if (v.is_int) {
            if (f.round < 0) v = n_int((long long)py_round((double)v.i, f.round));
        } else {
            v = n_dbl(py_round(v.d, f.round));
        }
    }
    const std::string& k = f.kind;
    if (k == "int") return v.is_int ? v_int(v.i) : v_int((long long)std::nearbyint(v.d));
    if (k == "num") return v_double(v.f());
    if (k == "auto") {
        if (v.is_int) return v_str(std::to_string(v.i));
        double x = v.d;
        if (std::isfinite(x) && std::floor(x) == x && std::fabs(x) < 1e21) return v_str(int_str(x));
        return v_str(py_repr(x));
    }
    if (k == "float") return v_str(py_repr(v.f()));
    if (k == "fixed") return v_str(fixed_str(v.f(), (int)f.digits));
    return num_value(v);
}

struct Step {
    int k = 0;  // 0 strip 1 lower 2 upper 3 split 4 affix 5 noop
    std::string a, b;
    long long idx = 0;
};

std::vector<Step> parse_steps(const J* j) {
    std::vector<Step> out;
    if (!j) return out;
    for (const J& st : j->a) {
        Step s;
        std::string k = st.a.empty() ? std::string() : j_str(&st.a[0]);
        if (k == "strip") s.k = 0;
        else if (k == "lower") s.k = 1;
        else if (k == "upper") s.k = 2;
        else if (k == "split") {
            s.k = 3;
            s.a = st.a.size() > 1 ? j_str(&st.a[1]) : std::string();
            s.idx = st.a.size() > 2 ? j_int(&st.a[2], 0) : 0;
        } else if (k == "affix") {
            s.k = 4;
            s.a = st.a.size() > 1 ? j_str(&st.a[1]) : std::string();
            s.b = st.a.size() > 2 ? j_str(&st.a[2]) : std::string();
        } else s.k = 5;
        out.push_back(s);
    }
    return out;
}

std::string apply_steps(std::string s, const std::vector<Step>& steps) {
    for (const Step& st : steps) {
        switch (st.k) {
            case 0: s = py_strip(s); break;
            case 1: s = py_lower(s); break;
            case 2: s = py_upper(s); break;
            case 3: {
                std::vector<std::string> parts = py_split(s, st.a);
                long long n = (long long)parts.size();
                long long i = st.idx;
                if (i < 0) i += n;
                s = (i >= 0 && i < n) ? parts[(size_t)i] : std::string();
                break;
            }
            case 4: s = st.a + s + st.b; break;
            default: break;
        }
    }
    return s;
}

struct Part {
    bool is_lit = false;
    std::string lit, col;
    std::vector<Step> steps;
};

struct Column {
    std::string name, op, src, mode, p, q;
    Value value;
    std::vector<Step> steps;
    Num a, b;
    NumFmt fmt;
    std::vector<Part> parts;
    size_t feat = 0;
};

struct KeyItem {
    bool is_feat = false;
    size_t feat = 0;
    std::string col;
};

struct Feature {
    std::string kind, agg, src;
    bool pre = false, look = false;
    std::vector<KeyItem> part;
    long long L = 0, R = 0, pre_n = -1;
    bool desc = false;
    Value first;
    long long W = 1;
    bool partial = true;
    bool has_pred = false, has_cond = false;
    Filter pred, cond;
    Value init;
    Num step;
    std::vector<std::pair<Filter, Value>> rules;
};

struct Spec {
    std::string format;
    bool textual = false;
    bool has_filter = false;
    Filter filter;
    std::vector<Feature> feats;
    std::vector<size_t> pre, post, look;
    std::vector<Column> cols;
};

Spec build_spec(const std::string& text) {
    J j = parse_json(text);
    Spec sp;
    sp.format = j_str(j.get("format"));
    sp.textual = sp.format == "csv" || sp.format == "tsv";
    const J* fl = j.get("filter");
    if (fl && fl->t != J::N) {
        sp.has_filter = true;
        sp.filter = parse_filter(*fl);
    }
    const J* fe = j.get("features");
    if (fe) {
        for (const J& x : fe->a) {
            Feature f;
            f.kind = j_str(x.get("kind"));
            f.agg = j_str(x.get("agg"));
            f.src = j_str(x.get("src"));
            f.pre = j_str(x.get("stage")) == "pre";
            f.look = j_str(x.get("stage")) == "look";
            const J* pt = x.get("part");
            if (pt)
                for (const J& ki : pt->a) {
                    KeyItem it;
                    if (ki.get("feat")) {
                        it.is_feat = true;
                        it.feat = (size_t)j_int(ki.get("feat"), 0);
                    } else {
                        it.col = j_str(ki.get("col"));
                    }
                    f.part.push_back(it);
                }
            f.L = j_int(x.get("L"), 0);
            f.R = j_int(x.get("R"), 0);
            f.pre_n = x.get("pre") ? j_int(x.get("pre"), -1) : -1;
            f.desc = truthy(x.get("desc"));
            const J* fi = x.get("first");
            f.first = fi ? j_value(*fi) : v_int(0);
            const J* w = x.get("W");
            f.W = truthy(w) ? j_int(w, 1) : 1;
            const J* pa = x.get("partial");
            f.partial = pa ? truthy(pa) : true;
            const J* pr = x.get("pred");
            if (pr && pr->t != J::N) { f.has_pred = true; f.pred = parse_filter(*pr); }
            const J* co = x.get("cond");
            if (co && co->t != J::N) { f.has_cond = true; f.cond = parse_filter(*co); }
            const J* in = x.get("init");
            f.init = in ? j_value(*in) : v_null();
            f.step = j_num(x.get("step"), n_int(1));
            const J* ru = x.get("rules");
            if (ru)
                for (const J& r : ru->a)
                    if (r.a.size() >= 2) f.rules.emplace_back(parse_filter(r.a[0]), j_value(r.a[1]));
            sp.feats.push_back(std::move(f));
        }
    }
    for (size_t k = 0; k < sp.feats.size(); k++)
        (sp.feats[k].pre ? sp.pre : (sp.feats[k].look ? sp.look : sp.post)).push_back(k);
    const J* cs = j.get("columns");
    if (cs) {
        for (const J& x : cs->a) {
            Column c;
            c.name = j_str(x.get("name"));
            c.op = j_str(x.get("op"));
            c.src = j_str(x.get("src"));
            const J* v = x.get("value");
            c.value = v ? j_value(*v) : v_null();
            c.steps = parse_steps(x.get("steps"));
            c.a = j_num(x.get("a"), n_int(1));
            c.b = j_num(x.get("b"), n_int(0));
            c.fmt = parse_fmt(x.get("format"));
            c.feat = (size_t)j_int(x.get("feat"), 0);
            c.mode = j_str(x.get("mode"));
            c.p = j_str(x.get("p"));
            c.q = j_str(x.get("q"));
            const J* ps = x.get("parts");
            if (ps) {
                for (const J& pj : ps->a) {
                    Part pt;
                    if (pj.get("lit")) {
                        pt.is_lit = true;
                        pt.lit = j_str(pj.get("lit"));
                    } else {
                        pt.col = j_str(pj.get("col"));
                        pt.steps = parse_steps(pj.get("steps"));
                    }
                    c.parts.push_back(std::move(pt));
                }
            }
            sp.cols.push_back(std::move(c));
        }
    }
    return sp;
}

Value eval_column(const Spec& sp, const Column& c, const Row& r, const std::vector<Value>& fv) {
    const std::string& op = c.op;
    if (op == "copy") return getf(&r, c.src);
    if (op == "const") return c.value;
    if (op == "str") {
        const Value& v = getf(&r, c.src);
        if (v.type == ValueType::Null) return v_null();
        return v_str(apply_steps(tostr(v), c.steps));
    }
    if (op == "linear") {
        std::optional<Num> x = to_num(getf(&r, c.src));
        if (!x) return sp.textual ? v_str("") : v_null();
        return fmt_num(n_add(n_mul(c.a, *x), c.b), c.fmt);
    }
    if (op == "concat") {
        std::string out;
        for (const Part& p : c.parts) out += p.is_lit ? p.lit : apply_steps(tostr(getf(&r, p.col)), p.steps);
        return v_str(out);
    }
    if (op == "feat") {
        const Value& fvk = c.feat < fv.size() ? fv[c.feat] : null_value();
        if (c.mode == "linear") {
            std::optional<Num> x = to_num(fvk);
            if (!x) return sp.textual ? v_str("") : v_null();
            return fmt_num(n_add(n_mul(c.a, *x), c.b), c.fmt);
        }
        if (c.mode == "affix") return v_str(c.p + tostr(fvk) + c.q);
        return fvk;
    }
    throw std::runtime_error("unknown column op " + op);
}

Num nsum(const std::deque<std::optional<Num>>& q, size_t& cnt) {
    Num s = n_int(0), c = n_int(0);
    cnt = 0;
    for (const auto& ox : q) {
        if (!ox) continue;
        cnt++;
        Num x = *ox;
        Num t = n_add(s, x);
        if (n_ge(n_abs(s), n_abs(x))) c = n_add(c, n_add(n_sub(s, t), x));
        else c = n_add(c, n_add(n_sub(x, t), s));
        s = t;
    }
    return n_add(s, c);
}

// ---------------------------------------------------------------------------
// Engine
// ---------------------------------------------------------------------------
void write_value(std::string& out, const Value& v);
inline void write_value_fwd(std::string& out, const Value& v) { write_value(out, v); }
struct LItem {
    long long seq = 0;
    Value v;
};

struct FState {
    Num s = n_int(0);
    long long c = 0;
    std::deque<std::optional<Num>> q;
    Value v = v_null();
    // look-stage (partitioned) state
    std::map<std::string, std::pair<Value, Row>> sg;                     // pseg / pctr
    std::map<std::string, std::pair<Num, long long>> pc;                 // pcum
    std::map<std::string, std::pair<std::deque<LItem>, long long>> cw;   // cwin: items, pending
    std::map<std::string, std::vector<LItem>> gg;                        // grp: open groups
    std::map<std::string, std::string> gc;                               // grp: prefix -> key
};

struct HEnt {
    Row rec;
    std::vector<Value> fv;
    long long need = 0;
};

bool is_numv(const Value& v) { return v.type == ValueType::Int || v.type == ValueType::Double; }

bool val_less(const Value& a, const Value& b) {
    if (is_numv(a)) return n_lt(value_num(a), value_num(b));
    return a.string_value < b.string_value;
}

Value wagg(const std::string& agg, const std::vector<Value>& vals, size_t i, bool desc) {
    if (agg == "rn") return v_int((long long)i + 1);
    if (agg == "rn_end") return v_int((long long)(vals.size() - i));
    if (agg == "rank" || agg == "dense_rank") {
        const Value& c = vals[i];
        if (c.type == ValueType::Null) return v_null();
        bool cn = is_numv(c);
        std::vector<Value> better;
        for (const Value& v : vals) {
            if (v.type == ValueType::Null || is_numv(v) != cn) continue;
            if (!cn && v.type != ValueType::String) continue;
            if (desc ? val_less(c, v) : val_less(v, c)) better.push_back(v);
        }
        if (agg == "rank") return v_int((long long)better.size() + 1);
        std::sort(better.begin(), better.end(), val_less);
        long long d = 0;
        for (size_t k = 0; k < better.size(); k++)
            if (k == 0 || val_less(better[k - 1], better[k])) d++;
        return v_int(d + 1);
    }
    std::deque<std::optional<Num>> nums;
    for (const Value& v : vals)
        if (is_numv(v)) nums.push_back(value_num(v));
    if (agg == "count") return v_int((long long)nums.size());
    if (nums.empty()) return v_null();
    if (agg == "sum" || agg == "mean") {
        size_t cnt = 0;
        Num s = nsum(nums, cnt);
        if (agg == "sum") return num_value(s);
        return v_double(s.f() / (double)cnt);
    }
    std::vector<Num> ns;
    for (const auto& x : nums) ns.push_back(*x);
    if (agg == "min") {
        Num m = ns[0];
        for (const Num& x : ns) if (n_lt(x, m)) m = x;
        return num_value(m);
    }
    if (agg == "max") {
        Num m = ns[0];
        for (const Num& x : ns) if (n_lt(m, x)) m = x;
        return num_value(m);
    }
    if (agg == "median") {
        std::stable_sort(ns.begin(), ns.end(), n_lt);
        return num_value(ns[(ns.size() - 1) / 2]);
    }
    throw std::runtime_error("unknown aggregate " + agg);
}

std::string look_key(const Feature& f, const Row& rec, const std::vector<Value>& fv, long long n = -1) {
    std::string o = "[";
    size_t m = n < 0 ? f.part.size() : std::min((size_t)n, f.part.size());
    for (size_t k = 0; k < m; k++) {
        if (k) o += ',';
        const KeyItem& it = f.part[k];
        if (it.is_feat) write_value_fwd(o, it.feat < fv.size() ? fv[it.feat] : null_value());
        else write_value_fwd(o, getf(&rec, it.col));
    }
    return o + "]";
}

Value look_value(const Feature& f, const Row& rec) {
    if (f.src.empty()) return v_null();
    const Value& x = getf(&rec, f.src);
    std::optional<Num> n = to_num(x);
    if (n) return num_value(*n);
    if (x.type == ValueType::String && !x.string_value.empty()) return x;
    return v_null();
}

struct Pend {
    Row rec;
    std::vector<Value> fv;
};

struct EState {
    std::optional<Row> a;
    std::optional<Pend> pend;
    std::optional<Row> lk;
    std::vector<FState> fs;
    long long n = 0, h0 = 0;
    std::deque<HEnt> H;
};

Value feat_step(const Feature& f, FState& st, const Row& r, const Row* p) {
    if (f.kind == "cum") {
        if (f.agg == "count") {
            if (!f.has_pred || eval_filter(f.pred, &r, p, nullptr, nullptr)) st.c += 1;
            return v_int(st.c);
        }
        std::optional<Num> x = to_num(getf(&r, f.src));
        if (x) {
            st.s = n_add(st.s, *x);
            st.c += 1;
        }
        if (f.agg == "sum") return num_value(st.s);
        if (st.c) return v_double(st.s.f() / (double)st.c);
        return v_null();
    }
    if (f.kind == "win") {
        std::optional<Num> v;
        if (f.agg == "count") v = n_int((!f.has_pred || eval_filter(f.pred, &r, p, nullptr, nullptr)) ? 1 : 0);
        else v = to_num(getf(&r, f.src));
        st.q.push_back(v);
        while ((long long)st.q.size() > f.W) st.q.pop_front();
        if (!f.partial && (long long)st.q.size() < f.W) return v_null();
        size_t cnt = 0;
        Num s = nsum(st.q, cnt);
        if (f.agg == "mean") return cnt ? v_double(s.f() / (double)cnt) : v_null();
        return num_value(s);
    }
    if (f.kind == "seg") {
        if (f.has_cond && eval_filter(f.cond, &r, p, nullptr, &st.v)) st.v = num_value(n_add(value_num(st.v), f.step));
        return st.v;
    }
    if (f.kind == "mode") {
        Value cur = st.v;
        for (const auto& rl : f.rules) {
            if (eval_filter(rl.first, &r, p, nullptr, &cur)) {
                st.v = rl.second;
                break;
            }
        }
        return st.v;
    }
    throw std::runtime_error("unknown feature kind " + f.kind);
}

FState feat_init(const Feature& f) {
    FState s;
    if (f.kind != "cum" && f.kind != "win") s.v = f.init;
    return s;
}

struct Engine {
    const Spec* sp = nullptr;
    EState st;

    void reset() {
        st = EState();
        for (const Feature& f : sp->feats) st.fs.push_back(feat_init(f));
    }

    Row make_row(const Row& rec, const std::vector<Value>& fv) {
        Row out;
        for (const Column& c : sp->cols) out[c.name] = eval_column(*sp, c, rec, fv);
        return out;
    }

    void final_row(const Pend& pend, const Row* nxt, std::vector<Row>& outs) {
        const Row* a = st.a ? &*st.a : nullptr;
        if (sp->has_filter && !eval_filter(sp->filter, &pend.rec, a, nxt, nullptr)) return;
        std::vector<Value> fv = pend.fv;
        if (!sp->post.empty()) {
            const Row* lk = st.lk ? &*st.lk : nullptr;
            for (size_t k : sp->post) fv[k] = feat_step(sp->feats[k], st.fs[k], pend.rec, lk);
            st.lk = pend.rec;
        }
        if (!sp->look.empty()) {
            look_push(pend.rec, std::move(fv), outs);
            return;
        }
        outs.push_back(make_row(pend.rec, fv));
    }

    std::vector<Row> push(Row rec) {
        std::vector<Value> fv(sp->feats.size(), v_null());
        const Row* prev = st.pend ? &st.pend->rec : nullptr;
        for (size_t k : sp->pre) fv[k] = feat_step(sp->feats[k], st.fs[k], rec, prev);
        std::vector<Row> outs;
        std::optional<Pend> old = std::move(st.pend);
        if (old) final_row(*old, &rec, outs);
        if (old) st.a = std::move(old->rec);
        else st.a.reset();
        Pend np;
        np.rec = std::move(rec);
        np.fv = std::move(fv);
        st.pend = std::move(np);
        return outs;
    }

    std::vector<Row> finish() {
        std::vector<Row> outs;
        if (st.pend) {
            Pend old = std::move(*st.pend);
            st.pend.reset();
            final_row(old, nullptr, outs);
            st.a = std::move(old.rec);
        }
        if (!sp->look.empty() && !st.H.empty()) {
            look_finish();
            drain(outs);
        }
        return outs;
    }

    void resolve(long long seq, size_t k, Value v) {
        HEnt& e = st.H[(size_t)(seq - st.h0)];
        e.fv[k] = std::move(v);
        e.need -= 1;
    }

    Value cwin_eval(const Feature& f, const std::deque<LItem>& q, long long j) {
        long long lo = std::max(0LL, j - f.L);
        long long hi = std::min((long long)q.size(), j + f.R + 1);
        if (!f.partial && hi - lo < f.L + f.R + 1) return v_null();
        std::vector<Value> w;
        for (long long x = lo; x < hi; x++) w.push_back(q[(size_t)x].v);
        return wagg(f.agg, w, (size_t)(j - lo), f.desc);
    }

    void grp_close(const Feature& f, size_t k, FState& ls, const std::string& key) {
        auto it = ls.gg.find(key);
        if (it == ls.gg.end()) return;
        std::vector<LItem> lst = std::move(it->second);
        ls.gg.erase(it);
        std::vector<Value> vals;
        for (const LItem& x : lst) vals.push_back(x.v);
        for (size_t i = 0; i < lst.size(); i++) resolve(lst[i].seq, k, wagg(f.agg, vals, i, f.desc));
    }

    void look_push(const Row& rec, std::vector<Value> fv0, std::vector<Row>& outs) {
        long long seq = st.n++;
        st.H.push_back(HEnt());
        HEnt& ent = st.H.back();
        ent.rec = rec;
        ent.fv = std::move(fv0);
        for (size_t k : sp->look) {
            const Feature& f = sp->feats[k];
            FState& ls = st.fs[k];
            HEnt& en = st.H.back();
            std::vector<Value>& fv = en.fv;
            std::string key = look_key(f, rec, fv);
            if (f.kind == "pseg" || f.kind == "pctr") {
                auto it = ls.sg.find(key);
                Value v;
                if (f.kind == "pseg") {
                    if (it == ls.sg.end()) v = f.init;
                    else {
                        v = it->second.first;
                        if (f.has_cond && eval_filter(f.cond, &rec, &it->second.second, nullptr, &v))
                            v = num_value(n_add(value_num(v), f.step));
                    }
                } else {
                    const Row* pr = it == ls.sg.end() ? nullptr : &it->second.second;
                    const Value* ps = it == ls.sg.end() ? nullptr : &it->second.first;
                    if (f.has_cond && eval_filter(f.cond, &rec, pr, nullptr, ps)) v = f.init;
                    else if (it == ls.sg.end()) v = f.first;
                    else v = num_value(n_add(value_num(it->second.first), f.step));
                }
                ls.sg[key] = std::make_pair(v, rec);
                fv[k] = v;
            } else if (f.kind == "pcum") {
                auto& e = ls.pc[key];
                if (f.agg == "count") {
                    e.second += 1;
                    fv[k] = v_int(e.second);
                } else {
                    std::optional<Num> x = to_num(getf(&rec, f.src));
                    if (x) {
                        e.first = n_add(e.first, *x);
                        e.second += 1;
                    }
                    if (f.agg == "sum") fv[k] = num_value(e.first);
                    else fv[k] = e.second ? v_double(e.first.f() / (double)e.second) : v_null();
                }
            } else if (f.kind == "cwin") {
                auto& e = ls.cw[key];
                std::deque<LItem>& q = e.first;
                LItem li;
                li.seq = seq;
                li.v = look_value(f, rec);
                q.push_back(li);
                e.second += 1;
                en.need += 1;
                if (e.second > f.R) {
                    long long j = (long long)q.size() - e.second;
                    e.second -= 1;
                    resolve(q[(size_t)j].seq, k, cwin_eval(f, q, j));
                }
                long long drop = (long long)q.size() - e.second - f.L;
                while (drop-- > 0) q.pop_front();
            } else if (f.kind == "grp") {
                if (f.pre_n >= 0) {
                    std::string pk = look_key(f, rec, fv, f.pre_n);
                    auto it = ls.gc.find(pk);
                    if (it != ls.gc.end() && it->second != key && ls.gg.count(it->second)) {
                        std::string old = it->second;
                        grp_close(f, k, ls, old);
                    }
                    ls.gc[pk] = key;
                }
                LItem li;
                li.seq = seq;
                li.v = look_value(f, rec);
                ls.gg[key].push_back(li);
                st.H.back().need += 1;
            }
        }
        drain(outs);
    }

    void look_finish() {
        for (size_t k : sp->look) {
            const Feature& f = sp->feats[k];
            FState& ls = st.fs[k];
            if (f.kind == "cwin") {
                for (auto& kv : ls.cw) {
                    auto& e = kv.second;
                    while (e.second > 0) {
                        long long j = (long long)e.first.size() - e.second;
                        e.second -= 1;
                        resolve(e.first[(size_t)j].seq, k, cwin_eval(f, e.first, j));
                    }
                }
            } else if (f.kind == "grp") {
                std::vector<std::string> keys;
                for (const auto& kv : ls.gg) keys.push_back(kv.first);
                for (const std::string& key : keys) grp_close(f, k, ls, key);
                ls.gc.clear();
            }
        }
    }

    void drain(std::vector<Row>& outs) {
        while (!st.H.empty() && st.H.front().need == 0) {
            outs.push_back(make_row(st.H.front().rec, st.H.front().fv));
            st.H.pop_front();
            st.h0++;
        }
    }
};

// ---- state (de)serialisation ----
void write_value(std::string& out, const Value& v) {
    switch (v.type) {
        case ValueType::Null: out += "null"; break;
        case ValueType::Bool: out += v.bool_value ? "true" : "false"; break;
        case ValueType::Int: out += std::to_string(v.int_value); break;
        case ValueType::Double: {
            double d = v.double_value;
            if (std::isnan(d)) out += "NaN";
            else if (std::isinf(d)) out += d > 0 ? "Infinity" : "-Infinity";
            else out += py_repr(d);
            break;
        }
        default: write_json_str(out, v.string_value);
    }
}

void write_row(std::string& out, const std::optional<Row>& r) {
    if (!r) {
        out += "null";
        return;
    }
    out += '{';
    bool first = true;
    for (const auto& kv : *r) {
        if (!first) out += ',';
        first = false;
        write_json_str(out, kv.first);
        out += ':';
        write_value(out, kv.second);
    }
    out += '}';
}

void write_items(std::string& o, const std::deque<LItem>& q) {
    o += '[';
    bool first = true;
    for (const LItem& x : q) {
        if (!first) o += ',';
        first = false;
        o += '[' + std::to_string(x.seq) + ',';
        write_value(o, x.v);
        o += ']';
    }
    o += ']';
}

void dump_look(std::string& o, const Feature& f, const FState& fs) {
    o += '{';
    bool first = true;
    auto sep = [&](const std::string& key) {
        if (!first) o += ',';
        first = false;
        write_json_str(o, key);
        o += ':';
    };
    if (f.kind == "pseg" || f.kind == "pctr") {
        for (const auto& kv : fs.sg) {
            sep(kv.first);
            o += '[';
            write_value(o, kv.second.first);
            o += ',';
            write_row(o, kv.second.second);
            o += ']';
        }
    } else if (f.kind == "pcum") {
        for (const auto& kv : fs.pc) {
            sep(kv.first);
            o += '[';
            write_value(o, num_value(kv.second.first));
            o += ',' + std::to_string(kv.second.second) + ']';
        }
    } else if (f.kind == "cwin") {
        for (const auto& kv : fs.cw) {
            sep(kv.first);
            o += '[';
            write_items(o, kv.second.first);
            o += ',' + std::to_string(kv.second.second) + ']';
        }
    } else if (f.kind == "grp") {
        o += "\"g\":{";
        bool f2 = true;
        for (const auto& kv : fs.gg) {
            if (!f2) o += ',';
            f2 = false;
            write_json_str(o, kv.first);
            o += ':';
            write_items(o, std::deque<LItem>(kv.second.begin(), kv.second.end()));
        }
        o += "},\"c\":{";
        f2 = true;
        for (const auto& kv : fs.gc) {
            if (!f2) o += ',';
            f2 = false;
            write_json_str(o, kv.first);
            o += ':';
            write_json_str(o, kv.second);
        }
        o += '}';
    }
    o += '}';
}

std::deque<LItem> load_items(const J& j) {
    std::deque<LItem> q;
    for (const J& x : j.a) {
        if (x.a.size() != 2) throw std::runtime_error("bad state");
        LItem li;
        li.seq = j_int(&x.a[0], 0);
        li.v = j_value(x.a[1]);
        q.push_back(li);
    }
    return q;
}

Row j_row(const J& j);

void load_look(const J& x, const Feature& f, FState& fs) {
    if (x.t != J::O) throw std::runtime_error("bad state");
    if (f.kind == "grp") {
        const J* g = x.get("g");
        const J* c = x.get("c");
        if (g)
            for (const auto& kv : g->o) {
                std::deque<LItem> q = load_items(kv.second);
                fs.gg[kv.first] = std::vector<LItem>(q.begin(), q.end());
            }
        if (c)
            for (const auto& kv : c->o) fs.gc[kv.first] = j_str(&kv.second);
        return;
    }
    for (const auto& kv : x.o) {
        const J& e = kv.second;
        if (e.t != J::A || e.a.size() != 2) throw std::runtime_error("bad state");
        if (f.kind == "pseg" || f.kind == "pctr") fs.sg[kv.first] = std::make_pair(j_value(e.a[0]), j_row(e.a[1]));
        else if (f.kind == "pcum") fs.pc[kv.first] = std::make_pair(j_num(&e.a[0], n_int(0)), j_int(&e.a[1], 0));
        else if (f.kind == "cwin") fs.cw[kv.first] = std::make_pair(load_items(e.a[0]), j_int(&e.a[1], 0));
    }
}

std::string dump_state(const Spec& sp, const EState& st, const std::vector<Row>* oq = nullptr, long long ob = 0,
                       unsigned long long off = 0) {
    std::string o = "{\"a\":";
    write_row(o, st.a);
    o += ",\"p\":";
    if (st.pend) {
        o += '[';
        write_row(o, st.pend->rec);
        o += ",[";
        for (size_t k = 0; k < st.pend->fv.size(); k++) {
            if (k) o += ',';
            write_value(o, st.pend->fv[k]);
        }
        o += "]]";
    } else {
        o += "null";
    }
    o += ",\"l\":";
    write_row(o, st.lk);
    o += ",\"f\":[";
    for (size_t k = 0; k < st.fs.size(); k++) {
        if (k) o += ',';
        const FState& f = st.fs[k];
        const std::string& kind = sp.feats[k].kind;
        if (kind == "cum") {
            o += '[';
            write_value(o, num_value(f.s));
            o += ',' + std::to_string(f.c) + ']';
        } else if (kind == "win") {
            o += '[';
            bool first = true;
            for (const auto& x : f.q) {
                if (!first) o += ',';
                first = false;
                if (x) write_value(o, num_value(*x));
                else o += "null";
            }
            o += ']';
        } else if (sp.feats[k].look) {
            dump_look(o, sp.feats[k], f);
        } else {
            write_value(o, f.v);
        }
    }
    o += "],\"n\":" + std::to_string(st.n) + ",\"h0\":" + std::to_string(st.h0) + ",\"H\":[";
    for (size_t k = 0; k < st.H.size(); k++) {
        if (k) o += ',';
        o += '[';
        write_row(o, st.H[k].rec);
        o += ",[";
        for (size_t x = 0; x < st.H[k].fv.size(); x++) {
            if (x) o += ',';
            write_value(o, st.H[k].fv[x]);
        }
        o += "]," + std::to_string(st.H[k].need) + ']';
    }
    o += ']';
    if (oq) {
        o += ",\"off\":" + std::to_string(off) + ",\"ob\":" + std::to_string(ob) + ",\"oq\":[";
        for (size_t k = 0; k < oq->size(); k++) {
            if (k) o += ',';
            write_row(o, (*oq)[k]);
        }
        o += ']';
    }
    o += '}';
    return o;
}

Row j_row(const J& j) {
    Row r;
    if (j.t != J::O) throw std::runtime_error("expected a JSON object");
    for (const auto& kv : j.o) r[kv.first] = j_value(kv.second);
    return r;
}

std::optional<Row> j_opt_row(const J* j) {
    if (!j || j->t == J::N) return std::nullopt;
    return j_row(*j);
}

bool load_state(const Spec& sp, const std::string& text, EState& st, std::deque<Row>* oq = nullptr, long long* ob = nullptr,
                long long* off = nullptr) {
    try {
        J j = parse_json(text);
        if (j.t != J::O) return false;
        EState ns;
        ns.a = j_opt_row(j.get("a"));
        ns.lk = j_opt_row(j.get("l"));
        const J* p = j.get("p");
        if (p && p->t == J::A && p->a.size() == 2) {
            Pend pd;
            pd.rec = j_row(p->a[0]);
            for (const J& x : p->a[1].a) pd.fv.push_back(j_value(x));
            if (pd.fv.size() != sp.feats.size()) return false;
            ns.pend = std::move(pd);
        }
        const J* f = j.get("f");
        if (!f || f->t != J::A || f->a.size() != sp.feats.size()) return false;
        for (size_t k = 0; k < sp.feats.size(); k++) {
            const J& x = f->a[k];
            FState fs;
            const std::string& kind = sp.feats[k].kind;
            if (kind == "cum") {
                if (x.t != J::A || x.a.size() != 2) return false;
                fs.s = j_num(&x.a[0], n_int(0));
                fs.c = j_int(&x.a[1], 0);
            } else if (kind == "win") {
                if (x.t != J::A) return false;
                for (const J& e : x.a) {
                    if (e.t == J::N) fs.q.push_back(std::nullopt);
                    else fs.q.push_back(j_num(&e, n_int(0)));
                }
            } else if (sp.feats[k].look) {
                load_look(x, sp.feats[k], fs);
            } else {
                fs.v = j_value(x);
            }
            ns.fs.push_back(std::move(fs));
        }
        ns.n = j_int(j.get("n"), 0);
        ns.h0 = j_int(j.get("h0"), 0);
        const J* H = j.get("H");
        if (H)
            for (const J& e : H->a) {
                if (e.t != J::A || e.a.size() != 3) return false;
                HEnt he;
                he.rec = j_row(e.a[0]);
                for (const J& v : e.a[1].a) he.fv.push_back(j_value(v));
                if (he.fv.size() != sp.feats.size()) return false;
                he.need = j_int(&e.a[2], 0);
                ns.H.push_back(std::move(he));
            }
        if (oq) {
            oq->clear();
            const J* q = j.get("oq");
            if (q)
                for (const J& r : q->a) oq->push_back(j_row(r));
            if (ob) *ob = q ? j_int(j.get("ob"), 0) : 0;
            if (off && j.get("off")) *off = j_int(j.get("off"), 0);
        }
        st = std::move(ns);
        return true;
    } catch (const std::exception&) {
        return false;
    }
}

// ---------------------------------------------------------------------------
// Input readers
// ---------------------------------------------------------------------------
class ByteReader {
public:
    ~ByteReader() { close(); }
    void open(const std::string& path, unsigned long long off) {
        close();
        f_ = std::fopen(path.c_str(), "rb");
        if (!f_) throw std::runtime_error("cannot open " + path);
        seek(off);
    }
    void close() {
        if (f_) std::fclose(f_);
        f_ = nullptr;
    }
    void seek(unsigned long long off) {
        if (fseeko(f_, (off_t)off, SEEK_SET) != 0) throw std::runtime_error("seek failed");
        i_ = n_ = 0;
        pos_ = off;
    }
    unsigned long long pos() const { return pos_; }
    int peek() {
        if (i_ >= n_ && !fill()) return -1;
        return (unsigned char)buf_[i_];
    }
    int get() {
        int c = peek();
        if (c >= 0) {
            i_++;
            pos_++;
        }
        return c;
    }
    // Reads one line (without the '\n'); returns false at EOF.
    bool line(std::string& out) {
        out.clear();
        if (peek() < 0) return false;
        while (true) {
            if (i_ >= n_ && !fill()) return true;
            const char* start = buf_.data() + i_;
            const void* nl = std::memchr(start, '\n', n_ - i_);
            if (nl) {
                size_t len = (size_t)((const char*)nl - start);
                out.append(start, len);
                i_ += len + 1;
                pos_ += len + 1;
                return true;
            }
            out.append(start, n_ - i_);
            pos_ += n_ - i_;
            i_ = n_;
        }
    }

private:
    bool fill() {
        if (!f_) return false;
        n_ = std::fread(buf_.data(), 1, buf_.size(), f_);
        i_ = 0;
        return n_ > 0;
    }
    std::FILE* f_ = nullptr;
    std::vector<char> buf_ = std::vector<char>(1 << 16);
    size_t i_ = 0, n_ = 0;
    unsigned long long pos_ = 0;
};

std::string rstrip_crlf(std::string s) {
    while (!s.empty() && (s.back() == '\r' || s.back() == '\n')) s.pop_back();
    return s;
}

std::vector<std::string> parse_csv_line(const std::string& s, char delim) {
    std::vector<std::string> out;
    std::string cur;
    size_t i = 0, n = s.size();
    bool at_start = true, quoted = false;
    while (i < n) {
        char c = s[i];
        if (quoted) {
            if (c == '"') {
                if (i + 1 < n && s[i + 1] == '"') {
                    cur += '"';
                    i += 2;
                    continue;
                }
                quoted = false;
                i++;
                continue;
            }
            cur += c;
            i++;
            continue;
        }
        if (c == delim) {
            out.push_back(cur);
            cur.clear();
            at_start = true;
            i++;
            continue;
        }
        if (c == '"' && at_start) {
            quoted = true;
            at_start = false;
            i++;
            continue;
        }
        at_start = false;
        cur += c;
        i++;
    }
    out.push_back(cur);
    return out;
}

class Source {
public:
    void open(const std::string& path, const std::string& fmt, unsigned long long start) {
        fmt_ = fmt;
        done_ = false;
        header_.clear();
        if (fmt == "csv" || fmt == "tsv") {
            delim_ = fmt == "csv" ? ',' : '\t';
            rd_.open(path, 0);
            std::string first;
            rd_.line(first);
            unsigned long long header_end = rd_.pos();
            if (first.compare(0, 3, "\xEF\xBB\xBF") == 0) first = first.substr(3);
            first = rstrip_crlf(first);
            if (!first.empty()) header_ = parse_csv_line(first, delim_);
            rd_.seek(start > header_end ? start : header_end);
        } else if (fmt == "jsonl" || fmt == "json") {
            rd_.open(path, start);
            if (start == 0) {
                if (rd_.get() == 0xEF && rd_.get() == 0xBB && rd_.get() == 0xBF) {
                } else {
                    rd_.seek(0);
                }
            }
        } else {
            throw std::runtime_error("unsupported format " + fmt);
        }
    }

    bool next(Row& rec, unsigned long long& end) {
        if (done_) return false;
        if (fmt_ == "csv" || fmt_ == "tsv") {
            std::string line;
            while (rd_.line(line)) {
                std::string s = rstrip_crlf(line);
                if (s.empty()) continue;
                std::vector<std::string> vals = parse_csv_line(s, delim_);
                rec.clear();
                for (size_t k = 0; k < header_.size(); k++) rec[header_[k]] = v_str(k < vals.size() ? vals[k] : std::string());
                end = rd_.pos();
                return true;
            }
            done_ = true;
            return false;
        }
        if (fmt_ == "jsonl") {
            std::string line;
            while (rd_.line(line)) {
                std::string s = rstrip_crlf(line);
                bool blank = true;
                for (char c : s)
                    if (!is_space_ascii((unsigned char)c)) { blank = false; break; }
                if (blank) continue;
                rec = j_row(parse_json(s));
                end = rd_.pos();
                return true;
            }
            done_ = true;
            return false;
        }
        // JSON array
        int c;
        while (true) {
            c = rd_.peek();
            if (c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == ',' || c == '[') {
                rd_.get();
                continue;
            }
            break;
        }
        if (c < 0 || c == ']') {
            done_ = true;
            return false;
        }
        if (c != '{') throw std::runtime_error("unexpected data in JSON array");
        std::string obj;
        int depth = 0;
        bool in_str = false, esc = false;
        while (true) {
            c = rd_.get();
            if (c < 0) throw std::runtime_error("truncated JSON array");
            obj += (char)c;
            if (in_str) {
                if (esc) esc = false;
                else if (c == '\\') esc = true;
                else if (c == '"') in_str = false;
                continue;
            }
            if (c == '"') in_str = true;
            else if (c == '{' || c == '[') depth++;
            else if (c == '}' || c == ']') {
                depth--;
                if (depth == 0) break;
            }
        }
        rec = j_row(parse_json(obj));
        end = rd_.pos();
        return true;
    }

private:
    std::string fmt_;
    char delim_ = ',';
    bool done_ = false;
    std::vector<std::string> header_;
    ByteReader rd_;
};

// ---------------------------------------------------------------------------
// Progress checkpoint
// ---------------------------------------------------------------------------
unsigned long long fnv1a(const std::string& s, unsigned long long h) {
    for (char ch : s) {
        h ^= (unsigned char)ch;
        h *= 1099511628211ULL;
    }
    return h;
}

std::string hex64(unsigned long long v) {
    char b[24];
    std::snprintf(b, sizeof b, "%016llx", v);
    return b;
}

std::string hash_hex(const std::string& s) {
    return hex64(fnv1a(s, 14695981039346656037ULL)) + hex64(fnv1a(s, 0x84222325cbf29ce4ULL ^ 0x5bd1e995ULL));
}

void put64(std::string& out, long long v) {
    unsigned long long u = (unsigned long long)v;
    for (int k = 0; k < 8; k++) out += (char)((u >> (8 * k)) & 0xFF);
}

long long get64(const char* p) {
    unsigned long long u = 0;
    for (int k = 7; k >= 0; k--) u = (u << 8) | (unsigned char)p[k];
    return (long long)u;
}

std::string join_path(const std::string& a, const std::string& b) {
    if (a.empty()) return b;
    if (a.back() == '/') return a + b;
    return a + "/" + b;
}

std::string absolute_path(const std::string& path) {
    std::string full = path;
    if (path.empty() || path[0] != '/') {
        std::vector<char> buf(4096);
        while (getcwd(buf.data(), buf.size()) == nullptr) {
            if (errno != ERANGE || buf.size() > (1u << 20)) return path;
            buf.resize(buf.size() * 2);
        }
        full = join_path(std::string(buf.data()), path);
    }
    std::vector<std::string> parts;
    size_t i = 0;
    while (i <= full.size()) {
        size_t j = full.find('/', i);
        if (j == std::string::npos) j = full.size();
        std::string comp = full.substr(i, j - i);
        if (comp == "..") {
            if (!parts.empty()) parts.pop_back();
        } else if (!comp.empty() && comp != ".") {
            parts.push_back(comp);
        }
        i = j + 1;
    }
    std::string out;
    for (const std::string& c : parts) out += "/" + c;
    return out.empty() ? "/" : out;
}

void make_dirs(const std::string& d) {
    std::string cur;
    size_t i = 0;
    while (i <= d.size()) {
        size_t j = d.find('/', i);
        if (j == std::string::npos) j = d.size();
        cur = d.substr(0, j);
        if (!cur.empty()) ::mkdir(cur.c_str(), 0755);
        i = j + 1;
    }
}

class Progress {
public:
    Progress(const std::string& cache_dir, const std::string& path, const std::string& sig) {
        std::string ap = absolute_path(path);
        std::string d = join_path(cache_dir, "cpp-" + hash_hex(sig + std::string(1, '\0') + ap).substr(0, 32));
        make_dirs(d);
        unsigned long long size = 0;
        struct stat stbuf;
        if (::stat(path.c_str(), &stbuf) == 0) size = (unsigned long long)stbuf.st_size;
        std::string head;
        {
            std::ifstream in(path, std::ios::binary);
            std::vector<char> b(1 << 16);
            in.read(b.data(), (std::streamsize)b.size());
            head.assign(b.data(), (size_t)in.gcount());
        }
        std::string meta = "{\"head\":\"" + hash_hex(head) + "\",\"module\":\"" + sig + "\",\"path\":";
        write_json_str(meta, ap);
        meta += ",\"size\":" + std::to_string(size) + "}";
        std::string meta_path = join_path(d, "meta.json");
        prog_path_ = join_path(d, "progress.bin");
        std::string old;
        {
            std::ifstream in(meta_path, std::ios::binary);
            if (in) old.assign(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
        }
        if (old != meta) {
            std::ofstream out(meta_path, std::ios::binary | std::ios::trunc);
            out << meta;
            out.close();
            std::remove(prog_path_.c_str());
        }
        {
            std::ofstream touch(prog_path_, std::ios::binary | std::ios::app);
        }
        f_.open(prog_path_, std::ios::in | std::ios::out | std::ios::binary);
    }

    bool read(long long& status, long long& count, long long& offset, std::string& blob, bool& has_state) {
        status = count = offset = 0;
        has_state = false;
        blob.clear();
        if (!f_.is_open()) return false;
        f_.clear();
        f_.seekg(0);
        char h[32];
        f_.read(h, 32);
        if (f_.gcount() < 32) {
            f_.clear();
            return false;
        }
        long long n = get64(h + 24);
        n_ = n;
        long long st = get64(h), ct = get64(h + 8), of = get64(h + 16);
        if (n > 0) {
            blob.resize((size_t)n);
            f_.read(&blob[0], n);
            if (f_.gcount() != n) {
                f_.clear();
                blob.clear();
                return false;
            }
            has_state = true;
        }
        f_.clear();
        status = st;
        count = ct;
        offset = of;
        return true;
    }

    void write(long long status, long long count, long long offset, const std::string& blob) {
        if (!f_.is_open()) return;
        std::string data;
        put64(data, status);
        put64(data, count);
        put64(data, offset);
        put64(data, (long long)blob.size());
        n_ = (long long)blob.size();
        data += blob;
        f_.clear();
        f_.seekp(0);
        f_.write(data.data(), (std::streamsize)data.size());
        f_.flush();
    }

    void write_count(long long count, long long offset) {
        if (!f_.is_open()) return;
        std::string data;
        put64(data, 0);
        put64(data, count);
        put64(data, offset);
        put64(data, n_);
        f_.clear();
        f_.seekp(0);
        f_.write(data.data(), (std::streamsize)data.size());
        f_.flush();
    }

private:
    long long n_ = 0;
    std::string prog_path_;
    std::fstream f_;
};

const char* const SPEC_JSON = @@SPEC@@;
const char* const SPEC_SIGNATURE = "@@SIG@@";

}  // namespace

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------
struct DynamicPreprocessor::Impl {
    std::size_t buffer = 1024;
    bool use_cache = false;
    std::string cache_dir;
    Spec spec;
    Engine eng;
    Source src;
    std::unique_ptr<Progress> prog;
    long long count = 0;
    unsigned long long last = 0;
    unsigned long long qend = 0;  // input offset matching the pending queue
    std::deque<Row> oq;           // completed rows not yet delivered
    long long skip = 0;           // rows to drop while replaying after a resume
    long long base = 0;           // delivered-row count at the last checkpoint
    int phase = 0;  // 0 closed, 1 reading, 2 finished, 3 done
    // a full state checkpoint is written at most every CKPT delivered rows;
    // resuming replays the deterministic engine from the last checkpoint
    static const long long CKPT = 64;

    void enqueue(std::vector<Row>&& rows, unsigned long long end) {
        if (prog && skip == 0 && count - base >= CKPT) {
            prog->write(0, count, (long long)end, dump_state(spec, eng.st, &rows, count, end));
            base = count;
        }
        for (Row& r : rows) oq.push_back(std::move(r));
        qend = end;
    }

    bool pop(Row& out) {
        while (!oq.empty()) {
            if (skip > 0) {
                skip--;
                oq.pop_front();
                continue;
            }
            out = std::move(oq.front());
            oq.pop_front();
            count++;
            if (prog) prog->write_count(count, (long long)qend);
            return true;
        }
        return false;
    }

    Impl() : spec(build_spec(SPEC_JSON)) {
        eng.sp = &spec;
        eng.reset();
    }
};

DynamicPreprocessor::DynamicPreprocessor(std::size_t buffer) : impl_(new Impl()) {
    impl_->buffer = buffer ? buffer : 1;
}

DynamicPreprocessor::DynamicPreprocessor(std::size_t buffer, const std::string& cache_dir) : impl_(new Impl()) {
    impl_->buffer = buffer ? buffer : 1;
    impl_->use_cache = true;
    impl_->cache_dir = cache_dir;
}

DynamicPreprocessor::~DynamicPreprocessor() = default;
DynamicPreprocessor::DynamicPreprocessor(DynamicPreprocessor&&) noexcept = default;
DynamicPreprocessor& DynamicPreprocessor::operator=(DynamicPreprocessor&&) noexcept = default;

void DynamicPreprocessor::open(const std::string& path) {
    Impl& m = *impl_;
    m.prog.reset();
    m.eng.sp = &m.spec;
    m.eng.reset();
    m.count = 0;
    m.oq.clear();
    m.skip = 0;
    m.base = 0;
    long long offset = 0;
    if (m.use_cache) {
        m.prog.reset(new Progress(m.cache_dir, path, SPEC_SIGNATURE));
        long long status = 0, count = 0;
        std::string blob;
        bool has_state = false;
        if (!m.prog->read(status, count, offset, blob, has_state)) {
            status = count = offset = 0;
            has_state = false;
        }
        bool restored = false;
        long long ob = 0;
        if (status != 0) {
            count = offset = 0;
            m.prog->write(0, 0, 0, std::string());
        } else if (has_state) {
            ob = count;
            restored = load_state(m.spec, blob, m.eng.st, &m.oq, &ob, &offset);
        }
        if (restored) {
            m.skip = count > ob ? count - ob : 0;
        } else {
            m.oq.clear();
            m.eng.reset();
            m.skip = count;
            offset = 0;
        }
        m.count = count;
        m.base = count - m.skip;
    }
    m.src.open(path, m.spec.format, (unsigned long long)offset);
    m.last = (unsigned long long)offset;
    m.qend = (unsigned long long)offset;
    m.phase = 1;
}

bool DynamicPreprocessor::next(Row& out) {
    Impl& m = *impl_;
    if (m.pop(out)) return true;
    if (m.phase == 1) {
        Row rec;
        unsigned long long end = 0;
        while (m.src.next(rec, end)) {
            m.last = end;
            std::vector<Row> rows = m.eng.push(std::move(rec));
            rec = Row();
            if (!rows.empty()) {
                m.enqueue(std::move(rows), end);
                if (m.pop(out)) return true;
            }
        }
        m.phase = 2;
        std::vector<Row> rows = m.eng.finish();
        if (!rows.empty()) {
            m.enqueue(std::move(rows), m.last);
            if (m.pop(out)) return true;
        }
    }
    if (m.phase == 2) {
        if (m.prog) m.prog->write(1, m.count, 0, std::string());
        m.prog.reset();
        m.phase = 3;
    }
    return false;
}

}  // namespace @@NS@@
