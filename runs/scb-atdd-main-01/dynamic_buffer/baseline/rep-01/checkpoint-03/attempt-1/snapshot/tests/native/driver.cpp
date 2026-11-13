#include "dynamic_preprocessor.h"
#include <cstdio>
#include <string>
#include <vector>
using namespace mod;

static std::string esc(const std::string& s) {
    std::string o = "\"";
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { o += '\\'; o += (char)c; }
        else if (c < 0x20) { char b[8]; snprintf(b, 8, "\\u%04x", c); o += b; }
        else o += (char)c;
    }
    return o + "\"";
}
static std::string enc(const Value& v) {
    char b[64];
    switch (v.type) {
    case ValueType::Null: return "[\"n\"]";
    case ValueType::Bool: return v.bool_value ? "[\"b\",true]" : "[\"b\",false]";
    case ValueType::Int: return "[\"i\"," + std::to_string(v.int_value) + "]";
    case ValueType::Double: snprintf(b, 64, "%.17g", v.double_value); return std::string("[\"d\",") + b + "]";
    default: return "[\"s\"," + esc(v.string_value) + "]";
    }
}
static std::string enc_rows(const std::vector<Row>& rows) {
    std::string o = "[";
    for (size_t i = 0; i < rows.size(); i++) {
        if (i) o += ",";
        o += "{";
        bool first = true;
        for (auto& kv : rows[i]) { if (!first) o += ","; first = false; o += esc(kv.first) + ":" + enc(kv.second); }
        o += "}";
    }
    return o + "]";
}
int main(int argc, char** argv) {
    std::string data = argv[1], cache = argv[2];
    std::string out = "{";
    size_t bs[] = {1, 2, 7, 1000};
    for (size_t b : bs) {
        DynamicPreprocessor p(b);
        p.open(data);
        std::vector<Row> rows; Row r;
        while (p.next(r)) rows.push_back(r);
        out += "\"b" + std::to_string(b) + "\":" + enc_rows(rows) + ",";
    }
    struct Plan { size_t b; std::vector<size_t> ch; };
    std::vector<Plan> plans = {{1, {1, 2, 5}}, {3, {4, 1, 13}}, {2, {0, 9, 3}}};
    for (auto& pl : plans) {
        std::string d = cache + "_" + std::to_string(pl.b);
        std::vector<Row> got; Row r;
        for (size_t k : pl.ch) {
            DynamicPreprocessor p(pl.b, d);
            p.open(d.empty() ? data : data);
            size_t n = 0;
            while (n < k && p.next(r)) { got.push_back(r); n++; }
        }
        DynamicPreprocessor p(pl.b, d);
        p.open(data);
        while (p.next(r)) got.push_back(r);
        out += "\"resume" + std::to_string(pl.b) + "\":" + enc_rows(got) + ",";
    }
    out.back() = '}';
    printf("%s\n", out.c_str());
}
