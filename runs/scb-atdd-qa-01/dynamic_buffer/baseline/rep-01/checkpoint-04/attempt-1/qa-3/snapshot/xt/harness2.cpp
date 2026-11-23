#include "dynamic_preprocessor.h"
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>
#include <cmath>
using namespace MODNS;

static void ws(const std::string& s) {
    putchar('"');
    for (unsigned char c : s) {
        if (c == '"') printf("\\\""); else if (c == '\\') printf("\\\\");
        else if (c < 0x20) printf("\\u%04x", c); else putchar(c);
    }
    putchar('"');
}
static void wd(double d) {
    if (std::isnan(d)) { printf("NaN"); return; }
    if (std::isinf(d)) { printf(d > 0 ? "Infinity" : "-Infinity"); return; }
    char b[64]; snprintf(b, 64, "%.17g", d); std::string s(b);
    if (s.find_first_of(".en") == std::string::npos) s += ".0";
    printf("%s", s.c_str());
}
int main(int argc, char** argv) {
    std::string cache = argv[1], path = argv[2];
    long n = atol(argv[3]); size_t buf = atol(argv[4]);
    DynamicPreprocessor* pre = cache == "-" ? new DynamicPreprocessor(buf) : new DynamicPreprocessor(buf, cache);
    pre->open(path);
    Row row; long cnt = 0;
    printf("[");
    long reopened = 0;
    for (;;) {
    if (n >= 0 && cnt == n && !reopened) { reopened = 1; pre->open(path); }
    if (!pre->next(row)) break;
        if (cnt) printf(",");
        cnt++;
        printf("{"); bool f = true;
        for (auto& kv : row) {
            if (!f) printf(","); f = false;
            ws(kv.first); printf(":");
            const Value& v = kv.second;
            switch (v.type) {
                case ValueType::Null: printf("null"); break;
                case ValueType::Bool: printf(v.bool_value ? "true" : "false"); break;
                case ValueType::Int: printf("%lld", v.int_value); break;
                case ValueType::Double: wd(v.double_value); break;
                case ValueType::String: ws(v.string_value); break;
            }
        }
        printf("}");
    }
    printf("]\n");
    delete pre;
}
