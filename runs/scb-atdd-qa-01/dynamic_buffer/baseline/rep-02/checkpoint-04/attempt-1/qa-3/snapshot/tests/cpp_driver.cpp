// Usage: drv <path> <cache> <plan-json-ish: buf,k;buf,k;...>
// Prints {"full":[...],"resumed":[...]} with Python-like typed JSON.
#include "dynamic_preprocessor.h"
#include <cstdio>
#include <cmath>
#include <cstdlib>
#include <iostream>
#include <sstream>
#include <vector>
using namespace MODNS;

static void ws(std::ostream& o, const std::string& s) {
    o << '"';
    for (unsigned char c : s) {
        if (c == '"') o << "\\\""; else if (c == '\\') o << "\\\\";
        else if (c < 0x20) { char b[8]; std::snprintf(b, 8, "\\u%04x", c); o << b; }
        else o << c;
    }
    o << '"';
}
static void wv(std::ostream& o, const Value& v) {
    switch (v.type) {
        case ValueType::Null: o << "null"; break;
        case ValueType::Bool: o << (v.bool_value ? "true" : "false"); break;
        case ValueType::Int: o << v.int_value; break;
        case ValueType::Double: { char b[64]; std::snprintf(b, 64, "%.17g", v.double_value);
            std::string s(b); if (s.find_first_of(".en") == std::string::npos) s += ".0"; o << "{\"f\":" << s << "}"; break; }
        default: ws(o, v.string_value);
    }
}
static void wrows(std::ostream& o, const std::vector<Row>& rows) {
    o << '[';
    for (size_t i = 0; i < rows.size(); i++) {
        if (i) o << ',';
        o << '{';
        bool f = true;
        for (auto& kv : rows[i]) { if (!f) o << ','; f = false; ws(o, kv.first); o << ':'; wv(o, kv.second); }
        o << '}';
    }
    o << ']';
}
int main(int argc, char** argv) {
    std::string path = argv[1], cache = argv[2], plan = argc > 3 ? argv[3] : "";
    std::vector<Row> full, res;
    { DynamicPreprocessor p(3); p.open(path); Row r; while (p.next(r)) full.push_back(r); }
    std::vector<DynamicPreprocessor*> keep;
    std::stringstream ss(plan);
    std::string item;
    while (std::getline(ss, item, ';')) {
        if (item.empty()) continue;
        size_t c = item.find(',');
        size_t buf = std::stoul(item.substr(0, c));
        long k = std::stol(item.substr(c + 1));
        auto* p = new DynamicPreprocessor(buf, cache);
        keep.push_back(p);
        p->open(path);
        Row r;
        long got = 0;
        if (k >= 0) k = std::min<long>(k, (long)(full.size() - res.size()));
        while ((k < 0 || got < k) && p->next(r)) { res.push_back(r); got++; }
        if (getenv("DRV_DEL")) { delete p; keep.pop_back(); }
    }
    std::cout << "{\"full\":"; wrows(std::cout, full); std::cout << ",\"resumed\":"; wrows(std::cout, res); std::cout << "}\n";
}
